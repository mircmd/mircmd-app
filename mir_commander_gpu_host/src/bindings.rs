wasmtime::component::bindgen!({
    path: "wit",
    world: "host",
    anyhow: true,
    imports: {
        default: trappable,
    },
    with: {
        "wasi:webgpu/webgpu.gpu-device": wasi_webgpu_wasmtime::Device,
        "wasi:webgpu/webgpu.gpu-texture": wasi_webgpu_wasmtime::Texture,
        "wasi:webgpu/webgpu.gpu-queue": wasi_webgpu_wasmtime::Queue,
    },
});
