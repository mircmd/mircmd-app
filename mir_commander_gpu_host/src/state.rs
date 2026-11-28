//! What the component sees of the host: the canvas (the swapchain of the window's native view)
//! and the node (bytes in the host's shared memory).

use std::borrow::Cow;
use std::sync::Arc;

use anyhow::{Context, Result};
use wasi_webgpu_wasmtime::{Device, Queue, Texture, WasiWebGpuCtx, WasiWebGpuCtxView};
use wasmtime::component::{HasData, Resource};
use wasmtime_wasi::{ResourceTable, WasiCtx, WasiCtxView, WasiView};
use wgpu_core::id::SurfaceId;
use wgpu_types::{
    CompositeAlphaMode, Extent3d, Origin3d, PresentMode, SurfaceConfiguration, SurfaceStatus, TexelCopyBufferLayout,
    TexelCopyTextureInfo, TextureAspect, TextureDimension, TextureFormat, TextureUsages,
};

use crate::bindings::mircmd::gpu::{canvas, node, ui};

/// The node's bytes in the host's mapping of its shared memory; replaced when the node is.
pub struct NodeView {
    pub node_type: String,
    pub ptr: usize,
    pub size: usize,
    pub version: u64,
    pub full_name: String,
    /// details of the changes since the program last asked
    pub changes: Vec<String>,
}

impl NodeView {
    fn bytes(&self) -> &[u8] {
        if self.size == 0 { &[] } else { unsafe { std::slice::from_raw_parts(self.ptr as *const u8, self.size) } }
    }
}

pub struct HostState {
    pub table: ResourceTable,
    pub wasi: WasiCtx,
    pub instance: Arc<wgpu_core::global::Global>,
    pub surface_id: SurfaceId,
    pub device: Option<Device>,
    pub width: u32,
    pub height: u32,
    pub format: TextureFormat,
    pub node: NodeView,
    /// the window is fully covered: the frame went to a scratch texture and is not presented
    pub skip_present: bool,
    /// frames actually presented on screen
    pub presented: u64,
    pub device_pixel_ratio: f32,
    /// what the program asked the interface to do during the current call, taken by the host after it
    pub ui_events: Vec<UiEvent>,
}

pub enum UiEvent {
    /// "control_panel_patch", "dialog", "dialog_patch" or "message_box", with JSON
    Text(&'static str, String),
    Notify(u32, String),
    SaveImage { path: String, width: u32, height: u32, rgba: Vec<u8> },
}

impl HostState {
    pub fn configure_surface(&mut self, device: &Device, width: u32, height: u32) -> Result<()> {
        self.width = width.max(1);
        self.height = height.max(1);
        self.device = Some(device.clone());
        let config = SurfaceConfiguration {
            usage: TextureUsages::RENDER_ATTACHMENT,
            format: self.format,
            width: self.width,
            height: self.height,
            present_mode: PresentMode::AutoVsync,
            desired_maximum_frame_latency: 2,
            alpha_mode: CompositeAlphaMode::Opaque,
            view_formats: vec![],
        };
        if let Some(error) = self.instance.surface_configure(self.surface_id, *device.device_id(), &config) {
            return Err(error.into());
        }
        Ok(())
    }

    /// A new texture every time: the program drops it after the frame, which destroys it in wgpu-core.
    fn scratch_texture(&mut self, device: &Device) -> Result<wgpu_core::id::TextureId> {
        let descriptor = wgpu_core::resource::TextureDescriptor {
            label: Some(Cow::Borrowed("occluded frame")),
            size: Extent3d { width: self.width, height: self.height, depth_or_array_layers: 1 },
            mip_level_count: 1,
            sample_count: 1,
            dimension: TextureDimension::D2,
            format: self.format,
            usage: TextureUsages::RENDER_ATTACHMENT,
            view_formats: vec![],
        };
        let (id, error) = self.instance.device_create_texture(*device.device_id(), &descriptor, None);
        if let Some(error) = error {
            return Err(error.into());
        }
        Ok(id)
    }
}

impl HasData for HostState {
    type Data<'a> = &'a mut HostState;
}

impl WasiView for HostState {
    fn ctx(&mut self) -> WasiCtxView<'_> {
        WasiCtxView { ctx: &mut self.wasi, table: &mut self.table }
    }
}

impl WasiWebGpuCtxView for HostState {
    fn webgpu_ctx(&mut self) -> WasiWebGpuCtx<'_> {
        WasiWebGpuCtx { instance: &self.instance, table: &mut self.table }
    }
}

impl canvas::Host for HostState {
    fn configure(&mut self, device: Resource<Device>, width: u32, height: u32) -> Result<()> {
        let device = self.table.get(&device).context("gpu device")?.clone();
        self.configure_surface(&device, width, height)
    }

    fn device_pixel_ratio(&mut self) -> Result<f32> {
        Ok(self.device_pixel_ratio)
    }

    fn dimensions(&mut self) -> Result<(u32, u32)> {
        Ok((self.width.max(1), self.height.max(1)))
    }

    fn current_texture(&mut self) -> Result<Resource<Texture>> {
        let device = self.device.clone().context("canvas is not configured")?;
        // the native view may have changed size (MDI layout, resize) since configure: reconfigure and retry once
        let mut status = None;
        for attempt in 0..2 {
            if attempt > 0 {
                let (width, height) = (self.width, self.height);
                self.configure_surface(&device, width, height)?;
            }
            let output =
                self.instance.surface_get_current_texture(self.surface_id, None).context("surface_get_current_texture")?;
            if let Some(texture_id) = output.texture {
                let texture = unsafe { device.connect_texture(texture_id) };
                return Ok(self.table.push(texture)?);
            }
            let occluded = matches!(output.status, SurfaceStatus::Occluded | SurfaceStatus::Timeout);
            status = Some(output.status);
            if occluded {
                break;
            }
        }
        if matches!(status, Some(SurfaceStatus::Occluded | SurfaceStatus::Timeout)) {
            // macOS reports a fully covered window as occluded: draw into a scratch texture, skip present
            let texture_id = self.scratch_texture(&device)?;
            self.skip_present = true;
            let texture = unsafe { device.connect_texture(texture_id) };
            return Ok(self.table.push(texture)?);
        }
        anyhow::bail!("no swapchain texture ({status:?})")
    }

    fn present(&mut self) -> Result<()> {
        if std::mem::take(&mut self.skip_present) {
            return Ok(());
        }
        self.instance.surface_present(self.surface_id).context("surface_present")?;
        self.presented += 1;
        Ok(())
    }
}

fn texture_format(name: &str) -> Option<(TextureFormat, u32)> {
    Some(match name {
        "r8unorm" => (TextureFormat::R8Unorm, 1),
        "r8uint" => (TextureFormat::R8Uint, 1),
        "r32uint" => (TextureFormat::R32Uint, 4),
        "r32float" => (TextureFormat::R32Float, 4),
        "rg32uint" => (TextureFormat::Rg32Uint, 8),
        "rg32float" => (TextureFormat::Rg32Float, 8),
        "rgba8unorm" => (TextureFormat::Rgba8Unorm, 4),
        "rgba32float" => (TextureFormat::Rgba32Float, 16),
        _ => return None,
    })
}

impl node::Host for HostState {
    fn node_type(&mut self) -> Result<String> {
        Ok(self.node.node_type.clone())
    }

    fn size(&mut self) -> Result<u64> {
        Ok(self.node.size as u64)
    }

    fn full_name(&mut self) -> Result<String> {
        Ok(self.node.full_name.clone())
    }

    fn changes(&mut self) -> Result<Vec<String>> {
        Ok(std::mem::take(&mut self.node.changes))
    }

    fn version(&mut self) -> Result<u64> {
        Ok(self.node.version)
    }

    fn read(&mut self, offset: u64, length: u64) -> Result<Result<Vec<u8>, String>> {
        let bytes = self.node.bytes();
        let range = (offset as usize)..(offset as usize).saturating_add(length as usize);
        Ok(bytes.get(range).map(|b| b.to_vec()).ok_or_else(|| format!("{length} bytes at {offset} are outside the node")))
    }

    fn upload_texture(&mut self, device: Resource<Device>, queue: Resource<Queue>, offset: u64, format: String,
                      width: u32, height: u32, bytes_per_row: u32) -> Result<Result<Resource<Texture>, String>> {
        let Some((format, texel)) = texture_format(&format) else {
            return Ok(Err(format!("unsupported texture format '{format}'")));
        };
        let bytes = self.node.bytes().get(offset as usize..).unwrap_or(&[]);
        let row = bytes_per_row as usize;
        if width == 0 || height == 0 || row < (width * texel) as usize || row % 256 != 0 {
            return Ok(Err(format!("invalid texture {width}x{height}, {bytes_per_row} bytes per row (a multiple of 256)")));
        }
        if (height as usize - 1) * row >= bytes.len() {
            return Ok(Err(format!("{height} rows of {row} bytes start beyond the node's {} bytes", self.node.size)));
        }
        let device = self.table.get(&device).context("gpu device")?.clone();
        let queue_id = **self.table.get(&queue).context("gpu queue")?;
        let descriptor = wgpu_core::resource::TextureDescriptor {
            label: Some(Cow::Borrowed("node")),
            size: Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: 1,
            sample_count: 1,
            dimension: TextureDimension::D2,
            format,
            usage: TextureUsages::TEXTURE_BINDING | TextureUsages::COPY_DST,
            view_formats: vec![],
        };
        let (texture_id, error) = self.instance.device_create_texture(*device.device_id(), &descriptor, None);
        if let Some(error) = error {
            return Ok(Err(error.to_string()));
        }
        // whole rows straight from shared memory; a partial last row through a small zero-padded copy
        let full = (bytes.len() / row).min(height as usize);
        let write = |y: usize, rows: usize, data: &[u8]| {
            let destination = TexelCopyTextureInfo {
                texture: texture_id,
                mip_level: 0,
                origin: Origin3d { x: 0, y: y as u32, z: 0 },
                aspect: TextureAspect::All,
            };
            let layout = TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(bytes_per_row), rows_per_image: None };
            let size = Extent3d { width, height: rows as u32, depth_or_array_layers: 1 };
            self.instance.queue_write_texture(queue_id, &destination, data, &layout, &size).map_err(|e| e.to_string())
        };
        if full > 0 {
            if let Err(error) = write(0, full, &bytes[..full * row]) {
                return Ok(Err(error));
            }
        }
        if full < height as usize {
            let mut last = vec![0u8; row];
            let rest = &bytes[full * row..];
            last[..rest.len().min(row)].copy_from_slice(&rest[..rest.len().min(row)]);
            if let Err(error) = write(full, 1, &last) {
                return Ok(Err(error));
            }
        }
        let texture = unsafe { device.connect_texture(texture_id) };
        Ok(Ok(self.table.push(texture)?))
    }
}

impl ui::Host for HostState {
    fn panel_patch(&mut self, operations: String) -> Result<()> {
        self.ui_events.push(UiEvent::Text("control_panel_patch", operations));
        Ok(())
    }

    fn dialog(&mut self, description: String) -> Result<()> {
        self.ui_events.push(UiEvent::Text("dialog", description));
        Ok(())
    }

    fn dialog_patch(&mut self, operations: String) -> Result<()> {
        self.ui_events.push(UiEvent::Text("dialog_patch", operations));
        Ok(())
    }

    fn message_box(&mut self, description: String) -> Result<()> {
        self.ui_events.push(UiEvent::Text("message_box", description));
        Ok(())
    }

    fn notify(&mut self, channel: u32, text: String) -> Result<()> {
        self.ui_events.push(UiEvent::Notify(channel, text));
        Ok(())
    }

    fn save_image(&mut self, path: String, width: u32, height: u32, rgba: Vec<u8>) -> Result<()> {
        anyhow::ensure!(rgba.len() as u64 == width as u64 * height as u64 * 4, "the image has a wrong size");
        self.ui_events.push(UiEvent::SaveImage { path, width, height, rgba });
        Ok(())
    }
}
