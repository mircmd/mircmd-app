use std::num::{NonZeroIsize, NonZeroU32};
use std::ptr::NonNull;

use raw_window_handle::{
    AppKitDisplayHandle, AppKitWindowHandle, DisplayHandle, HandleError, HasDisplayHandle,
    HasWindowHandle, RawDisplayHandle, RawWindowHandle, WaylandDisplayHandle, WaylandWindowHandle,
    Win32WindowHandle, WindowHandle, WindowsDisplayHandle, XcbDisplayHandle, XcbWindowHandle,
};

pub const PLATFORM_MACOS: u32 = 1;
pub const PLATFORM_WIN32: u32 = 2;
pub const PLATFORM_WAYLAND: u32 = 3;
pub const PLATFORM_X11: u32 = 4;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct HostWindow {
    pub platform: u32,
    pub window: u64,
    pub display: u64,
    pub width: u32,
    pub height: u32,
}

impl HostWindow {
    pub fn raw_window_handle(&self) -> Result<RawWindowHandle, HandleError> {
        match self.platform {
            PLATFORM_MACOS => appkit_window(self.window),
            PLATFORM_WIN32 => win32_window(self.window),
            PLATFORM_WAYLAND => wayland_window(self.window),
            PLATFORM_X11 => xcb_window(self.window),
            _ => Err(HandleError::NotSupported),
        }
    }

    pub fn raw_display_handle(&self) -> Result<RawDisplayHandle, HandleError> {
        match self.platform {
            PLATFORM_MACOS => Ok(RawDisplayHandle::AppKit(AppKitDisplayHandle::new())),
            PLATFORM_WIN32 => Ok(RawDisplayHandle::Windows(WindowsDisplayHandle::new())),
            PLATFORM_WAYLAND => wayland_display(self.display),
            PLATFORM_X11 => xcb_display(self.display),
            _ => Err(HandleError::NotSupported),
        }
    }
}

impl HasWindowHandle for HostWindow {
    fn window_handle(&self) -> Result<WindowHandle<'_>, HandleError> {
        Ok(unsafe { WindowHandle::borrow_raw(self.raw_window_handle()?) })
    }
}

impl HasDisplayHandle for HostWindow {
    fn display_handle(&self) -> Result<DisplayHandle<'_>, HandleError> {
        Ok(unsafe { DisplayHandle::borrow_raw(self.raw_display_handle()?) })
    }
}

fn appkit_window(window: u64) -> Result<RawWindowHandle, HandleError> {
    let view = NonNull::new(window as *mut _).ok_or(HandleError::Unavailable)?;
    Ok(RawWindowHandle::AppKit(AppKitWindowHandle::new(view)))
}

fn win32_window(window: u64) -> Result<RawWindowHandle, HandleError> {
    let hwnd = NonZeroIsize::new(window as isize).ok_or(HandleError::Unavailable)?;
    Ok(RawWindowHandle::Win32(Win32WindowHandle::new(hwnd)))
}

fn wayland_window(window: u64) -> Result<RawWindowHandle, HandleError> {
    let surface = NonNull::new(window as *mut _).ok_or(HandleError::Unavailable)?;
    Ok(RawWindowHandle::Wayland(WaylandWindowHandle::new(surface)))
}

fn wayland_display(display: u64) -> Result<RawDisplayHandle, HandleError> {
    let display = NonNull::new(display as *mut _).ok_or(HandleError::Unavailable)?;
    Ok(RawDisplayHandle::Wayland(WaylandDisplayHandle::new(display)))
}

fn xcb_window(window: u64) -> Result<RawWindowHandle, HandleError> {
    let window = NonZeroU32::new(window as u32).ok_or(HandleError::Unavailable)?;
    Ok(RawWindowHandle::Xcb(XcbWindowHandle::new(window)))
}

fn xcb_display(display: u64) -> Result<RawDisplayHandle, HandleError> {
    let connection = NonNull::new(display as *mut core::ffi::c_void).map(|ptr| ptr.cast());
    Ok(RawDisplayHandle::Xcb(XcbDisplayHandle::new(connection, 0)))
}
