import ctypes
from ctypes import wintypes
import time
import comtypes

from dxcam import DXCamera
from dxcam._libs.d3d11 import (
    D3D11_BOX,
    D3D11_TEXTURE2D_DESC,
    D3D11_USAGE_DEFAULT,
    DXGI_FORMAT_B8G8R8A8_UNORM,
    ID3D11Texture2D,
)
from dxcam._libs.dxgi import (
    DXGI_OUTDUPL_FLAG_NONE,
    IDXGIOutput5,
    IDXGIOutputDuplication,
)
from dxcam.core.dxgi_duplicator import DXGIDuplicator

DXGI_FORMAT_R16G16B16A16_FLOAT = 10
D3D11_BIND_CONSTANT_BUFFER = 0x4
D3D11_BIND_SHADER_RESOURCE = 0x8
D3D11_BIND_RENDER_TARGET = 0x20
D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST = 4
SDR_WHITE_SCALE_TTL_SECONDS = 0.5

QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11

_VS_HLSL = b"""
float4 main(uint id : SV_VertexID) : SV_Position {
    float2 uv = float2((id << 1) & 2, id & 2);
    return float4(uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
}
"""

_PS_HLSL = b"""
Texture2D<float4> src_tex : register(t0);
cbuffer Params : register(b0) {
    float inv_sdr_scale;
    uint offset_x;
    uint offset_y;
    uint _pad;
};
float3 linear_to_srgb(float3 lin) {
    lin = saturate(lin);
    float3 lo = lin * 12.92;
    float3 hi = 1.055 * pow(max(lin, 1e-10), 1.0 / 2.4) - 0.055;
    return (lin <= 0.0031308) ? lo : hi;
}
float4 main(float4 pos : SV_Position) : SV_Target {
    int2 xy = int2(pos.xy) + int2(offset_x, offset_y);
    float3 lin = src_tex.Load(int3(xy, 0)).rgb * inv_sdr_scale;
    return float4(linear_to_srgb(lin), 1.0);
}
"""

_SHADER_BYTECODE_CACHE = {}


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("infoType", wintypes.UINT),
        ("id", wintypes.UINT),
        ("adapterId", _LUID),
        ("raw", ctypes.c_byte * 48),
    ]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", wintypes.WCHAR * 32),
    ]


class _DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("SDRWhiteLevel", wintypes.ULONG),
    ]


class D3D11_BUFFER_DESC(ctypes.Structure):
    _fields_ = [
        ("ByteWidth", wintypes.UINT),
        ("Usage", wintypes.UINT),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
        ("StructureByteStride", wintypes.UINT),
    ]


class D3D11_SUBRESOURCE_DATA(ctypes.Structure):
    _fields_ = [
        ("pSysMem", ctypes.c_void_p),
        ("SysMemPitch", wintypes.UINT),
        ("SysMemSlicePitch", wintypes.UINT),
    ]


class D3D11_VIEWPORT(ctypes.Structure):
    _fields_ = [
        ("TopLeftX", ctypes.c_float),
        ("TopLeftY", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
        ("MinDepth", ctypes.c_float),
        ("MaxDepth", ctypes.c_float),
    ]


class _ParamsBuffer(ctypes.Structure):
    _fields_ = [
        ("inv_sdr_scale", ctypes.c_float),
        ("offset_x", wintypes.UINT),
        ("offset_y", wintypes.UINT),
        ("_pad", wintypes.UINT),
    ]


class _ID3DBlob(comtypes.IUnknown):
    _iid_ = comtypes.GUID("{8ba5fb08-5195-40e2-ac58-0d989c3a0102}")
    _methods_ = [
        comtypes.STDMETHOD(ctypes.c_void_p, "GetBufferPointer"),
        comtypes.STDMETHOD(ctypes.c_size_t, "GetBufferSize"),
    ]


class _ID3D11DeviceChild(comtypes.IUnknown):
    _iid_ = comtypes.GUID("{1841e5c8-16b0-489b-bcc8-44cfb0d5deae}")
    _methods_ = [
        comtypes.STDMETHOD(None, "GetDevice"),
        comtypes.STDMETHOD(comtypes.HRESULT, "GetPrivateData"),
        comtypes.STDMETHOD(comtypes.HRESULT, "SetPrivateData"),
        comtypes.STDMETHOD(comtypes.HRESULT, "SetPrivateDataInterface"),
    ]


class _ID3D11Buffer(_ID3D11DeviceChild):
    _iid_ = comtypes.GUID("{48570b85-d1ee-4fcd-a250-eb350722b037}")
    _methods_ = [
        comtypes.STDMETHOD(None, "GetType"),
        comtypes.STDMETHOD(None, "SetEvictionPriority"),
        comtypes.STDMETHOD(wintypes.UINT, "GetEvictionPriority"),
        comtypes.STDMETHOD(None, "GetDesc", [ctypes.POINTER(D3D11_BUFFER_DESC)]),
    ]


class _ID3D11View(_ID3D11DeviceChild):
    _iid_ = comtypes.GUID("{839d1216-bb2e-412b-b7f4-a9dbebe08ed1}")
    _methods_ = [comtypes.STDMETHOD(None, "GetResource")]


class _ID3D11ShaderResourceView(_ID3D11View):
    _iid_ = comtypes.GUID("{b0e06fe0-8192-4e1a-b1ca-36d7414710b2}")
    _methods_ = [comtypes.STDMETHOD(None, "GetDesc")]


class _ID3D11RenderTargetView(_ID3D11View):
    _iid_ = comtypes.GUID("{dfdba067-0b8d-4865-875b-d7b4516cc164}")
    _methods_ = [comtypes.STDMETHOD(None, "GetDesc")]


class _ID3D11VertexShader(_ID3D11DeviceChild):
    _iid_ = comtypes.GUID("{3b301d64-d678-4289-8897-22f8928b72f3}")
    _methods_ = []


class _ID3D11PixelShader(_ID3D11DeviceChild):
    _iid_ = comtypes.GUID("{ea82e40d-51dc-4f33-93d4-db7c9125ae8c}")
    _methods_ = []


class _ID3D11Device(comtypes.IUnknown):
    _iid_ = comtypes.GUID("{db6f6ddb-ac77-4e88-8253-819df9bbf140}")
    _methods_ = [
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreateBuffer",
            [ctypes.POINTER(D3D11_BUFFER_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_ID3D11Buffer))],
        ),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateTexture1D"),
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreateTexture2D",
            [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ID3D11Texture2D))],
        ),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateTexture3D"),
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreateShaderResourceView",
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_ID3D11ShaderResourceView))],
        ),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateUnorderedAccessView"),
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreateRenderTargetView",
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_ID3D11RenderTargetView))],
        ),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateDepthStencilView"),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateInputLayout"),
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreateVertexShader",
            [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_ID3D11VertexShader))],
        ),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateGeometryShader"),
        comtypes.STDMETHOD(comtypes.HRESULT, "CreateGeometryShaderWithStreamOutput"),
        comtypes.STDMETHOD(
            comtypes.HRESULT,
            "CreatePixelShader",
            [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_ID3D11PixelShader))],
        ),
    ]


class _ID3D11DeviceContext(_ID3D11DeviceChild):
    _iid_ = comtypes.GUID("{c0bfa96c-e089-44fb-8eaf-26f8796190da}")
    _methods_ = [
        comtypes.STDMETHOD(None, "VSSetConstantBuffers"),
        comtypes.STDMETHOD(None, "PSSetShaderResources", [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]),
        comtypes.STDMETHOD(None, "PSSetShader", [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
        comtypes.STDMETHOD(None, "PSSetSamplers"),
        comtypes.STDMETHOD(None, "VSSetShader", [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
        comtypes.STDMETHOD(None, "DrawIndexed"),
        comtypes.STDMETHOD(None, "Draw", [wintypes.UINT, wintypes.UINT]),
        comtypes.STDMETHOD(comtypes.HRESULT, "Map"),
        comtypes.STDMETHOD(None, "Unmap"),
        comtypes.STDMETHOD(None, "PSSetConstantBuffers", [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]),
        comtypes.STDMETHOD(None, "IASetInputLayout", [ctypes.c_void_p]),
        comtypes.STDMETHOD(None, "IASetVertexBuffers"),
        comtypes.STDMETHOD(None, "IASetIndexBuffer"),
        comtypes.STDMETHOD(None, "DrawIndexedInstanced"),
        comtypes.STDMETHOD(None, "DrawInstanced"),
        comtypes.STDMETHOD(None, "GSSetConstantBuffers"),
        comtypes.STDMETHOD(None, "GSSetShader"),
        comtypes.STDMETHOD(None, "IASetPrimitiveTopology", [wintypes.UINT]),
        comtypes.STDMETHOD(None, "VSSetShaderResources"),
        comtypes.STDMETHOD(None, "VSSetSamplers"),
        comtypes.STDMETHOD(None, "Begin"),
        comtypes.STDMETHOD(None, "End"),
        comtypes.STDMETHOD(comtypes.HRESULT, "GetData"),
        comtypes.STDMETHOD(None, "SetPredication"),
        comtypes.STDMETHOD(None, "GSSetShaderResources"),
        comtypes.STDMETHOD(None, "GSSetSamplers"),
        comtypes.STDMETHOD(None, "OMSetRenderTargets", [wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]),
        comtypes.STDMETHOD(None, "OMSetRenderTargetsAndUnorderedAccessViews"),
        comtypes.STDMETHOD(None, "OMSetBlendState", [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
        comtypes.STDMETHOD(None, "OMSetDepthStencilState", [ctypes.c_void_p, wintypes.UINT]),
        comtypes.STDMETHOD(None, "SOSetTargets"),
        comtypes.STDMETHOD(None, "DrawAuto"),
        comtypes.STDMETHOD(None, "DrawIndexedInstancedIndirect"),
        comtypes.STDMETHOD(None, "DrawInstancedIndirect"),
        comtypes.STDMETHOD(None, "Dispatch"),
        comtypes.STDMETHOD(None, "DispatchIndirect"),
        comtypes.STDMETHOD(None, "RSSetState", [ctypes.c_void_p]),
        comtypes.STDMETHOD(None, "RSSetViewports", [wintypes.UINT, ctypes.POINTER(D3D11_VIEWPORT)]),
        comtypes.STDMETHOD(None, "RSSetScissorRects"),
        comtypes.STDMETHOD(
            None,
            "CopySubresourceRegion",
            [
                ctypes.c_void_p,
                wintypes.UINT,
                wintypes.UINT,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.c_void_p,
                wintypes.UINT,
                ctypes.POINTER(D3D11_BOX),
            ],
        ),
        comtypes.STDMETHOD(None, "CopyResource", [ctypes.c_void_p, ctypes.c_void_p]),
        comtypes.STDMETHOD(
            None,
            "UpdateSubresource",
            [
                ctypes.c_void_p,
                wintypes.UINT,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.UINT,
                wintypes.UINT,
            ],
        ),
    ]


def monitor_sdr_white_scale(device_name):
    if not device_name:
        return 1.0
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        num_paths = wintypes.UINT()
        num_modes = wintypes.UINT()
        if user32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        ) != 0:
            return 1.0
        paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (_DISPLAYCONFIG_MODE_INFO * num_modes.value)()
        if user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        ) != 0:
            return 1.0
        for index in range(num_paths.value):
            path = paths[index]
            source_name = _DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            source_name.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            source_name.header.size = ctypes.sizeof(source_name)
            source_name.header.adapterId = path.sourceInfo.adapterId
            source_name.header.id = path.sourceInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(source_name)) != 0:
                continue
            if source_name.viewGdiDeviceName != device_name:
                continue
            white_level = _DISPLAYCONFIG_SDR_WHITE_LEVEL()
            white_level.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
            white_level.header.size = ctypes.sizeof(white_level)
            white_level.header.adapterId = path.targetInfo.adapterId
            white_level.header.id = path.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(white_level)) == 0 and white_level.SDRWhiteLevel > 0:
                return max(0.1, white_level.SDRWhiteLevel / 1000.0)
    except OSError:
        return 1.0
    return 1.0


def _compile_hlsl(source, target):
    key = (source, target)
    cached = _SHADER_BYTECODE_CACHE.get(key)
    if cached is not None:
        return cached
    compiler = ctypes.WinDLL("d3dcompiler_47.dll")
    compiler.D3DCompile.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.POINTER(_ID3DBlob)),
        ctypes.POINTER(ctypes.POINTER(_ID3DBlob)),
    ]
    compiler.D3DCompile.restype = comtypes.HRESULT
    code = ctypes.POINTER(_ID3DBlob)()
    error = ctypes.POINTER(_ID3DBlob)()
    hr = compiler.D3DCompile(
        source, len(source), None, None, None, b"main", target, 1 << 15, 0, ctypes.byref(code), ctypes.byref(error)
    )
    if hr != 0:
        detail = (
            ctypes.string_at(error.GetBufferPointer(), error.GetBufferSize()).decode("utf-8", "replace")
            if error
            else f"HRESULT={hr:#x}"
        )
        raise RuntimeError(f"D3DCompile failed for {target.decode()}: {detail}")
    bytecode = ctypes.string_at(code.GetBufferPointer(), code.GetBufferSize())
    _SHADER_BYTECODE_CACHE[key] = bytecode
    return bytecode


class D3D11HDRConverter:
    def __init__(self, device):
        self._device = device.device.QueryInterface(_ID3D11Device)
        self._context = device.im_context.QueryInterface(_ID3D11DeviceContext)
        vs_code = _compile_hlsl(_VS_HLSL, b"vs_4_0")
        ps_code = _compile_hlsl(_PS_HLSL, b"ps_4_0")
        self._vs = ctypes.POINTER(_ID3D11VertexShader)()
        self._ps = ctypes.POINTER(_ID3D11PixelShader)()
        self._device.CreateVertexShader(vs_code, len(vs_code), None, ctypes.byref(self._vs))
        self._device.CreatePixelShader(ps_code, len(ps_code), None, ctypes.byref(self._ps))
        cb_desc = D3D11_BUFFER_DESC(
            ByteWidth=ctypes.sizeof(_ParamsBuffer),
            Usage=D3D11_USAGE_DEFAULT,
            BindFlags=D3D11_BIND_CONSTANT_BUFFER,
        )
        self._cb = ctypes.POINTER(_ID3D11Buffer)()
        self._device.CreateBuffer(ctypes.byref(cb_desc), None, ctypes.byref(self._cb))
        self._rt_tex = None
        self._rtv = None
        self._rt_size = (0, 0)
        self._srv_copy_tex = None
        self._srv_copy_size = (0, 0)

    def _ensure_render_target(self, width, height):
        if self._rt_size == (width, height) and self._rt_tex is not None:
            return
        self._rtv = None
        self._rt_tex = None
        desc = D3D11_TEXTURE2D_DESC()
        desc.Width = width
        desc.Height = height
        desc.MipLevels = 1
        desc.ArraySize = 1
        desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM
        desc.SampleDesc.Count = 1
        desc.Usage = D3D11_USAGE_DEFAULT
        desc.BindFlags = D3D11_BIND_RENDER_TARGET
        texture = ctypes.POINTER(ID3D11Texture2D)()
        self._device.CreateTexture2D(ctypes.byref(desc), None, ctypes.byref(texture))
        rtv = ctypes.POINTER(_ID3D11RenderTargetView)()
        self._device.CreateRenderTargetView(ctypes.cast(texture, ctypes.c_void_p), None, ctypes.byref(rtv))
        self._rt_tex = texture
        self._rtv = rtv
        self._rt_size = (width, height)

    def _ensure_srv_copy_texture(self, width, height):
        if self._srv_copy_size == (width, height) and self._srv_copy_tex is not None:
            return self._srv_copy_tex
        self._srv_copy_tex = None
        desc = D3D11_TEXTURE2D_DESC()
        desc.Width = width
        desc.Height = height
        desc.MipLevels = 1
        desc.ArraySize = 1
        desc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT
        desc.SampleDesc.Count = 1
        desc.Usage = D3D11_USAGE_DEFAULT
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE
        texture = ctypes.POINTER(ID3D11Texture2D)()
        self._device.CreateTexture2D(ctypes.byref(desc), None, ctypes.byref(texture))
        self._srv_copy_tex = texture
        self._srv_copy_size = (width, height)
        return texture

    def convert(self, src_texture, src_desc, offset_x, offset_y, width, height, sdr_scale, dst_stage_texture):
        self._ensure_render_target(width, height)
        sample_texture = src_texture
        sample_x = offset_x
        sample_y = offset_y
        if not (src_desc.BindFlags & D3D11_BIND_SHADER_RESOURCE):
            sample_texture = self._ensure_srv_copy_texture(width, height)
            box = D3D11_BOX(
                left=offset_x,
                top=offset_y,
                front=0,
                right=offset_x + width,
                bottom=offset_y + height,
                back=1,
            )
            self._context.CopySubresourceRegion(
                ctypes.cast(sample_texture, ctypes.c_void_p),
                0,
                0,
                0,
                0,
                ctypes.cast(src_texture, ctypes.c_void_p),
                0,
                ctypes.byref(box),
            )
            sample_x = 0
            sample_y = 0

        srv = ctypes.POINTER(_ID3D11ShaderResourceView)()
        self._device.CreateShaderResourceView(ctypes.cast(sample_texture, ctypes.c_void_p), None, ctypes.byref(srv))
        null_arr = (ctypes.c_void_p * 1)(None)
        try:
            params = _ParamsBuffer(
                inv_sdr_scale=1.0 / max(0.1, float(sdr_scale)),
                offset_x=sample_x,
                offset_y=sample_y,
                _pad=0,
            )
            self._context.UpdateSubresource(ctypes.cast(self._cb, ctypes.c_void_p), 0, None, ctypes.byref(params), 0, 0)
            viewport = D3D11_VIEWPORT(0.0, 0.0, float(width), float(height), 0.0, 1.0)
            rtv_arr = (ctypes.c_void_p * 1)(ctypes.cast(self._rtv, ctypes.c_void_p))
            srv_arr = (ctypes.c_void_p * 1)(ctypes.cast(srv, ctypes.c_void_p))
            cb_arr = (ctypes.c_void_p * 1)(ctypes.cast(self._cb, ctypes.c_void_p))

            self._context.IASetInputLayout(None)
            self._context.IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST)
            self._context.VSSetShader(ctypes.cast(self._vs, ctypes.c_void_p), None, 0)
            self._context.PSSetShader(ctypes.cast(self._ps, ctypes.c_void_p), None, 0)
            self._context.PSSetShaderResources(0, 1, srv_arr)
            self._context.PSSetConstantBuffers(0, 1, cb_arr)
            self._context.RSSetState(None)
            self._context.RSSetViewports(1, ctypes.byref(viewport))
            self._context.OMSetBlendState(None, None, 0xFFFFFFFF)
            self._context.OMSetDepthStencilState(None, 0)
            self._context.OMSetRenderTargets(1, rtv_arr, None)
            self._context.Draw(3, 0)
        finally:
            self._context.PSSetShaderResources(0, 1, null_arr)
            self._context.OMSetRenderTargets(1, null_arr, None)
            del srv
        self._context.CopyResource(
            ctypes.cast(dst_stage_texture, ctypes.c_void_p),
            ctypes.cast(self._rt_tex, ctypes.c_void_p),
        )

    def release(self):
        self._rtv = None
        self._rt_tex = None
        self._rt_size = (0, 0)
        self._srv_copy_tex = None
        self._srv_copy_size = (0, 0)
        self._cb = None
        self._vs = None
        self._ps = None
        self._context = None
        self._device = None


class HDRDXGIDuplicator(DXGIDuplicator):
    def _duplicate_output(self, output, device):
        output_ptr = output.output
        if self._try_duplicate_output1(output_ptr=output_ptr, device=device):
            return
        output_ptr.DuplicateOutput(device.device, ctypes.byref(self.duplicator))

    def release(self):
        if self.duplicator is not None:
            self.release_frame()
            self.duplicator = None

    def _try_duplicate_output1(self, output_ptr, device):
        try:
            output5 = output_ptr.QueryInterface(IDXGIOutput5)
        except comtypes.COMError:
            return False

        supported_formats = (ctypes.c_uint * 2)(
            DXGI_FORMAT_R16G16B16A16_FLOAT,
            DXGI_FORMAT_B8G8R8A8_UNORM,
        )
        try:
            output5.DuplicateOutput1(
                ctypes.cast(device.device, ctypes.c_void_p),
                DXGI_OUTDUPL_FLAG_NONE,
                len(supported_formats),
                supported_formats,
                ctypes.byref(self.duplicator),
            )
            return True
        except comtypes.COMError:
            self.duplicator = ctypes.POINTER(IDXGIOutputDuplication)()
            return False


class HDRDXCamera(DXCamera):
    def __init__(self, *args, **kwargs):
        self._hdr_converter = None
        self._sdr_scale = 1.0
        self._sdr_scale_at = 0.0
        super().__init__(*args, **kwargs)

    def _create_duplicator(self):
        self._sdr_scale_at = 0.0
        if self.backend == "dxgi":
            return HDRDXGIDuplicator(output=self._output, device=self._device)
        return super()._create_duplicator()

    def _current_sdr_white_scale(self):
        now = time.monotonic()
        if self._sdr_scale_at == 0.0 or now - self._sdr_scale_at >= SDR_WHITE_SCALE_TTL_SECONDS:
            self._sdr_scale = monitor_sdr_white_scale(self._output.devicename)
            self._sdr_scale_at = now
        return self._sdr_scale

    def _copy_region_to_stage(self, region):
        src_desc = D3D11_TEXTURE2D_DESC()
        self._duplicator.texture.GetDesc(ctypes.byref(src_desc))
        if src_desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM:
            return super()._copy_region_to_stage(region)
        if src_desc.Format != DXGI_FORMAT_R16G16B16A16_FLOAT:
            raise RuntimeError(f"Unsupported DXGI frame format: {src_desc.Format}")
        memory_region = self._region_to_memory_region(region)
        memory_width = memory_region[2] - memory_region[0]
        memory_height = memory_region[3] - memory_region[1]
        if self._stagesurf.width != memory_width or self._stagesurf.height != memory_height:
            self._clear_stage_surface()
            self._stagesurf.rebuild(output=self._output, device=self._device, dim=(memory_width, memory_height))
        if self._hdr_converter is None:
            self._hdr_converter = D3D11HDRConverter(self._device)
        sdr_scale = self._current_sdr_white_scale()
        try:
            self._hdr_converter.convert(
                self._duplicator.texture,
                src_desc,
                memory_region[0],
                memory_region[1],
                memory_width,
                memory_height,
                sdr_scale,
                self._stagesurf.texture,
            )
        finally:
            self._release_frame_if_early_release()
        return region[2] - region[0], region[3] - region[1]

    def _clear_stage_surface(self):
        if getattr(self, "_stagesurf", None) is not None and self._stagesurf.texture is not None:
            self._stagesurf.width = 0
            self._stagesurf.height = 0
            self._stagesurf.texture = None
            self._stagesurf.interface = None

    def _release_hdr_converter(self):
        converter, self._hdr_converter = self._hdr_converter, None
        self._sdr_scale_at = 0.0
        if converter is not None:
            converter.release()

    def _release_recovery_resources(self):
        self._release_hdr_converter()
        self._clear_stage_surface()
        super()._release_recovery_resources()

    def release(self):
        self.stop()
        self._release_hdr_converter()
        self._clear_stage_surface()
        super().release()
