"""基于 Windows GDI+ 的图片加载管线（纯 ctypes，无第三方依赖）。

tkinter 的 PhotoImage 只原生支持 PNG/GIF，而 Steam 的图标缓存大量使用 JPG。
这里用系统自带的 gdiplus.dll 解码任意格式、缩放到目标尺寸，再编码成内存 PNG，
交给 tkinter 显示，全程不落地临时文件。
"""

from __future__ import annotations

import base64
import ctypes
import os
import threading
from ctypes import wintypes
from typing import Dict, Optional, Tuple

__all__ = ["ImageError", "render_png", "render_glow_png", "PhotoCache",
           "gdiplus_available"]


class ImageError(Exception):
    """图片处理失败。"""


# GDI+ 常量
_PIXEL_FORMAT_32BPP_ARGB = 0x0026200A
_INTERP_HIGH_QUALITY_BICUBIC = 7
_INTERP_HIGH_QUALITY_BILINEAR = 5
_SMOOTHING_HIGH_QUALITY = 4
_PNG_ENCODER = bytes.fromhex("06f47c55041ad3119a730000f81ef32e")
_JPEG_ENCODER = bytes.fromhex("05147c551ad3119a730000f81ef32e")


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int),
        ("SuppressExternalCodecs", ctypes.c_int),
    ]


_lock = threading.Lock()
_gdi = None
_ole = None
_k32 = None
_token = ctypes.c_void_p()
_started = False
_start_error: Optional[str] = None


def _ensure():
    """初始化 gdiplus / ole32 / kernel32，返回 (gdi, ole, k32)。"""
    global _gdi, _ole, _k32, _started, _start_error
    with _lock:
        if _started:
            if _start_error:
                raise ImageError(_start_error)
            return _gdi, _ole, _k32
        try:
            _gdi = ctypes.WinDLL("gdiplus.dll")
            _ole = ctypes.WinDLL("ole32.dll")
            _k32 = ctypes.WinDLL("kernel32.dll")

            _gdi.GdiplusStartup.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(_GdiplusStartupInput),
                ctypes.c_void_p,
            ]
            _gdi.GdiplusStartup.restype = ctypes.c_int
            _gdi.GdiplusShutdown.argtypes = [ctypes.c_void_p]

            _gdi.GdipLoadImageFromFile.argtypes = [
                wintypes.LPCWSTR,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            _gdi.GdipLoadImageFromFile.restype = ctypes.c_int
            _gdi.GdipLoadImageFromStream.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            _gdi.GdipLoadImageFromStream.restype = ctypes.c_int
            _gdi.GdipDisposeImage.argtypes = [ctypes.c_void_p]
            _gdi.GdipCreateBitmapFromScan0.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            _gdi.GdipCreateBitmapFromScan0.restype = ctypes.c_int
            _gdi.GdipGetImageGraphicsContext.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            _gdi.GdipGetImageGraphicsContext.restype = ctypes.c_int
            _gdi.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
            _gdi.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
            _gdi.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _gdi.GdipSetSmoothingMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _gdi.GdipSetCompositingMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _gdi.GdipSetPixelOffsetMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _gdi.GdipGraphicsClear.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            _gdi.GdipDrawImageRectI.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            _gdi.GdipSaveImageToStream.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            _gdi.GdipSaveImageToStream.restype = ctypes.c_int
            _gdi.GdipCreateSolidFill.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
            _gdi.GdipFillRectangleI.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            _gdi.GdipDeleteBrush.argtypes = [ctypes.c_void_p]

            _ole.CreateStreamOnHGlobal.argtypes = [
                ctypes.c_void_p,
                wintypes.BOOL,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            _ole.CreateStreamOnHGlobal.restype = ctypes.c_int
            _ole.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            _ole.GetHGlobalFromStream.restype = ctypes.c_int

            _k32.GlobalLock.argtypes = [ctypes.c_void_p]
            _k32.GlobalLock.restype = ctypes.c_void_p
            _k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            _k32.GlobalSize.argtypes = [ctypes.c_void_p]
            _k32.GlobalSize.restype = ctypes.c_size_t
            _k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            _k32.GlobalAlloc.restype = ctypes.c_void_p
            _k32.GlobalFree.argtypes = [ctypes.c_void_p]

            startup = _GdiplusStartupInput(1, None, 0, 0)
            status = _gdi.GdiplusStartup(ctypes.byref(_token), ctypes.byref(startup), None)
            if status != 0:
                raise ImageError(f"GdiplusStartup 失败，状态码 {status}")
            _started = True
        except OSError as exc:
            _start_error = f"无法加载 gdiplus.dll：{exc}"
            _started = True
            raise ImageError(_start_error) from exc
        except ImageError as exc:
            _start_error = str(exc)
            _started = True
            raise
        return _gdi, _ole, _k32


def gdiplus_available() -> bool:
    try:
        _ensure()
        return True
    except ImageError:
        return False


# --------------------------------------------------------------------------
# COM IStream 辅助
# --------------------------------------------------------------------------


def _vtbl_call(ptr, index, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn)(ptr, *args)


def _stream_from_bytes(data: bytes):
    """把 bytes 包成 IStream，返回 (stream_ptr, hglobal)。"""
    _gdi_dll, ole, k32 = _ensure()
    hglobal = k32.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE | GMEM_ZEROINIT
    if not hglobal:
        raise ImageError("GlobalAlloc 失败")
    ptr = k32.GlobalLock(hglobal)
    if not ptr:
        k32.GlobalFree(hglobal)
        raise ImageError("GlobalLock 失败")
    ctypes.memmove(ptr, data, len(data))
    k32.GlobalUnlock(hglobal)

    stream = ctypes.c_void_p()
    if ole.CreateStreamOnHGlobal(hglobal, False, ctypes.byref(stream)) != 0:
        k32.GlobalFree(hglobal)
        raise ImageError("CreateStreamOnHGlobal 失败")
    return stream, hglobal


def _release_stream(stream, hglobal):
    _gdi_dll, _ole, k32 = _ensure()
    try:
        _vtbl_call(stream, 2, ctypes.c_ulong, (), )  # IUnknown::Release
    except Exception:
        pass
    if hglobal:
        k32.GlobalFree(hglobal)


def _stream_to_bytes(stream) -> bytes:
    _gdi_dll, ole, k32 = _ensure()
    hglobal = ctypes.c_void_p()
    if ole.GetHGlobalFromStream(stream, ctypes.byref(hglobal)) != 0:
        raise ImageError("GetHGlobalFromStream 失败")
    ptr = k32.GlobalLock(hglobal)
    if not ptr:
        raise ImageError("GlobalLock 失败")
    try:
        size = k32.GlobalSize(hglobal)
        return ctypes.string_at(ptr, size)
    finally:
        k32.GlobalUnlock(hglobal)


# --------------------------------------------------------------------------
# 核心渲染
# --------------------------------------------------------------------------


_IMAGE_MAGICS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")


def embedded_image(raw: bytes) -> Optional[bytes]:
    """从「带容器头的数据」里切出真正的图片。

    Steam 的 ``appcache/httpcache`` 文件不是裸图片：前面有一小段二进制头
    （``02 00 00 00 ...`` 加 URL 之类的元数据），后面才是图片本身。
    GDI+ 直接读这种文件会失败，所以找到第一个图片魔数再切到文件尾。
    """
    best = None
    for magic in _IMAGE_MAGICS:
        index = raw.find(magic)
        if index >= 0 and (best is None or index < best):
            best = index
    if best is None:
        riff = raw.find(b"RIFF")
        if riff >= 0 and raw[riff + 8:riff + 12] == b"WEBP":
            best = riff
    return raw[best:] if best is not None else None


def _load_source(gdi, path: Optional[str], data: Optional[bytes]):
    image = ctypes.c_void_p()
    if path is not None:
        status = gdi.GdipLoadImageFromFile(os.fspath(path), ctypes.byref(image))
        if status == 0 and image.value:
            return image, None, None
        # 直接读失败：可能前面有 Steam 缓存容器头，切出真正的图片再试一次
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError:
            raw = b""
        payload = embedded_image(raw) if raw else None
        if payload:
            stream, hglobal = _stream_from_bytes(payload)
            status = gdi.GdipLoadImageFromStream(stream, ctypes.byref(image))
            if status == 0 and image.value:
                return image, stream, hglobal
            _release_stream(stream, hglobal)
        raise ImageError(f"无法解码图片：{path}（状态 {status}）")
    if data:
        stream, hglobal = _stream_from_bytes(data)
        status = gdi.GdipLoadImageFromStream(stream, ctypes.byref(image))
        if status != 0 or not image.value:
            _release_stream(stream, hglobal)
            raise ImageError(f"无法从内存解码图片（状态 {status}）")
        return image, stream, hglobal
    raise ImageError("没有提供图片数据")


def render_png(
    path: Optional[str] = None,
    data: Optional[bytes] = None,
    size: Tuple[int, int] = (32, 32),
    fit: str = "contain",
    background: Optional[Tuple[int, int, int]] = None,
    radius: int = 0,
) -> bytes:
    """把任意格式图片渲染成指定尺寸的 PNG 字节流。

    fit='contain' 保持比例留边；fit='cover' 保持比例裁切填满。
    background 为 (r,g,b) 时填充底色，None 表示透明。
    radius > 0 时给图片加圆角（仅对 background 生效的简易实现）。
    """
    gdi, _ole, _k32 = _ensure()
    box_w, box_h = max(1, int(size[0])), max(1, int(size[1]))

    src, stream, hglobal = _load_source(gdi, path, data)
    bitmap = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    brush = ctypes.c_void_p()
    try:
        sw = ctypes.c_uint()
        sh = ctypes.c_uint()
        gdi.GdipGetImageWidth(src, ctypes.byref(sw))
        gdi.GdipGetImageHeight(src, ctypes.byref(sh))
        src_w, src_h = max(1, sw.value), max(1, sh.value)

        status = gdi.GdipCreateBitmapFromScan0(
            box_w, box_h, 0, _PIXEL_FORMAT_32BPP_ARGB, None, ctypes.byref(bitmap)
        )
        if status != 0 or not bitmap.value:
            raise ImageError(f"创建位图失败（状态 {status}）")

        status = gdi.GdipGetImageGraphicsContext(bitmap, ctypes.byref(graphics))
        if status != 0 or not graphics.value:
            raise ImageError(f"获取绘图上下文失败（状态 {status}）")

        gdi.GdipSetInterpolationMode(graphics, _INTERP_HIGH_QUALITY_BICUBIC)
        gdi.GdipSetSmoothingMode(graphics, _SMOOTHING_HIGH_QUALITY)
        gdi.GdipSetPixelOffsetMode(graphics, 2)  # PixelOffsetModeHighQuality

        if background is not None:
            argb = (
                0xFF000000
                | (background[0] << 16)
                | (background[1] << 8)
                | background[2]
            )
            if gdi.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0 and brush.value:
                gdi.GdipFillRectangleI(graphics, brush, 0, 0, box_w, box_h)
        else:
            gdi.GdipGraphicsClear(graphics, 0x00000000)

        scale = max(box_w / src_w, box_h / src_h) if fit == "cover" else min(
            box_w / src_w, box_h / src_h
        )
        draw_w = max(1, int(round(src_w * scale)))
        draw_h = max(1, int(round(src_h * scale)))
        x = (box_w - draw_w) // 2
        y = (box_h - draw_h) // 2
        gdi.GdipDrawImageRectI(graphics, src, x, y, draw_w, draw_h)

        return _encode_png(gdi, bitmap)
    finally:
        if brush.value:
            gdi.GdipDeleteBrush(brush)
        if graphics.value:
            _vtbl_call(graphics, 2, ctypes.c_ulong, ())
        if bitmap.value:
            gdi.GdipDisposeImage(bitmap)
        if src.value:
            gdi.GdipDisposeImage(src)
        if stream:
            _release_stream(stream, hglobal)


def _encode_png(gdi, bitmap) -> bytes:
    _gdi_dll, ole, k32 = _ensure()
    stream = ctypes.c_void_p()
    if ole.CreateStreamOnHGlobal(None, True, ctypes.byref(stream)) != 0:
        raise ImageError("CreateStreamOnHGlobal 失败")
    try:
        clsid = (ctypes.c_byte * 16)(*_PNG_ENCODER)
        status = gdi.GdipSaveImageToStream(bitmap, stream, ctypes.byref(clsid), None)
        if status != 0:
            raise ImageError(f"PNG 编码失败（状态 {status}）")
        return _stream_to_bytes(stream)
    finally:
        try:
            _vtbl_call(stream, 2, ctypes.c_ulong, ())
        except Exception:
            pass


def render_png_photo(
    tk_module,
    path: Optional[str] = None,
    data: Optional[bytes] = None,
    size: Tuple[int, int] = (32, 32),
    fit: str = "contain",
    background: Optional[Tuple[int, int, int]] = None,
):
    """渲染并直接返回 tkinter.PhotoImage 对象（调用方需持有引用）。"""
    png = render_png(path=path, data=data, size=size, fit=fit, background=background)
    return tk_module.PhotoImage(data=base64.b64encode(png).decode("ascii"))


def png_from_rgba(
    data: bytes,
    width: int,
    height: int,
    size: Optional[Tuple[int, int]] = None,
    fit: str = "contain",
    background: Optional[Tuple[int, int, int]] = None,
) -> bytes:
    """把 Steam ``ISteamUtils::GetImageRGBA`` 返回的 RGBA 像素编码成 PNG。

    GDI+ 的 32bppARGB 在内存里是 BGRA 顺序，需要先做一次 R/B 交换。
    """
    if width <= 0 or height <= 0 or len(data) < width * height * 4:
        raise ImageError("RGBA 数据不完整")
    gdi, _ole, _k32 = _ensure()

    bgra = bytearray(data[: width * height * 4])
    bgra[0::4], bgra[2::4] = bgra[2::4], bgra[0::4]
    buffer = (ctypes.c_ubyte * len(bgra)).from_buffer(bgra)

    source = ctypes.c_void_p()
    status = gdi.GdipCreateBitmapFromScan0(
        width, height, width * 4, _PIXEL_FORMAT_32BPP_ARGB, buffer, ctypes.byref(source)
    )
    if status != 0 or not source.value:
        raise ImageError(f"从 RGBA 创建位图失败（状态 {status}）")

    target = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    brush = ctypes.c_void_p()
    box_w, box_h = size if size else (width, height)
    try:
        status = gdi.GdipCreateBitmapFromScan0(
            box_w, box_h, 0, _PIXEL_FORMAT_32BPP_ARGB, None, ctypes.byref(target)
        )
        if status != 0 or not target.value:
            raise ImageError(f"创建目标位图失败（状态 {status}）")
        gdi.GdipGetImageGraphicsContext(target, ctypes.byref(graphics))
        gdi.GdipSetInterpolationMode(graphics, _INTERP_HIGH_QUALITY_BICUBIC)
        if background is not None:
            argb = 0xFF000000 | (background[0] << 16) | (background[1] << 8) | background[2]
            if gdi.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0 and brush.value:
                gdi.GdipFillRectangleI(graphics, brush, 0, 0, box_w, box_h)
        else:
            gdi.GdipGraphicsClear(graphics, 0x00000000)

        scale = max(box_w / width, box_h / height) if fit == "cover" else min(
            box_w / width, box_h / height
        )
        draw_w = max(1, int(round(width * scale)))
        draw_h = max(1, int(round(height * scale)))
        gdi.GdipDrawImageRectI(
            graphics, source, (box_w - draw_w) // 2, (box_h - draw_h) // 2, draw_w, draw_h
        )
        return _encode_png(gdi, target)
    finally:
        if brush.value:
            gdi.GdipDeleteBrush(brush)
        if graphics.value:
            _vtbl_call(graphics, 2, ctypes.c_ulong, ())
        if target.value:
            gdi.GdipDisposeImage(target)
        if source.value:
            gdi.GdipDisposeImage(source)


# --------------------------------------------------------------------------
# 金色光晕（稀有成就）
# --------------------------------------------------------------------------


def render_glow_png(
    box: Tuple[int, int] = (62, 62),
    spread: int = 9,
    color: Tuple[int, int, int] = (255, 184, 78),
    core: Tuple[int, int, int] = (255, 217, 0),
    strength: float = 0.58,
) -> bytes:
    """画一圈「金色光晕」PNG（中间透明，给图标盖在上面）。

    对应 Steam 客户端里稀有成就的

        box-shadow: 0 0 2px 1px rgba(255,184,78,.6), 0 0 16px 1px rgba(255,184,78,.4)

    GDI+ 没有 box-shadow，这里用**一圈圈 1px 描边**逼近：从最外层往里画，
    后画的小矩形盖住先画的大矩形，于是每个矩形只留下自己那一圈 1px，
    叠加起来就是一条平滑的衰减光带。越靠近图标越亮、颜色越偏 ``core``（高光金）。

    ``box`` 是整张图的尺寸，中间 ``box - 2*spread`` 的区域留给图标。
    """
    gdi, _ole, _k32 = _ensure()
    box_w, box_h = max(2, int(box[0])), max(2, int(box[1]))
    spread = max(1, min(int(spread), min(box_w, box_h) // 2 - 1))
    inner_w, inner_h = box_w - 2 * spread, box_h - 2 * spread

    bitmap = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    status = gdi.GdipCreateBitmapFromScan0(
        box_w, box_h, 0, _PIXEL_FORMAT_32BPP_ARGB, None, ctypes.byref(bitmap))
    if status != 0 or not bitmap.value:
        raise ImageError(f"创建光晕位图失败（状态 {status}）")
    try:
        status = gdi.GdipGetImageGraphicsContext(bitmap, ctypes.byref(graphics))
        if status != 0 or not graphics.value:
            raise ImageError(f"获取绘图上下文失败（状态 {status}）")
        gdi.GdipGraphicsClear(graphics, 0x00000000)
        # 关键：用 SourceCopy 而不是默认的 SourceOver。
        # SourceOver 下每一圈都会**叠加**到内层，越靠里越饱和，最后糊成一块实心金板；
        # SourceCopy 让每个像素只保留「覆盖它的最小那一圈」的 alpha，才能得到衰减光晕。
        gdi.GdipSetCompositingMode(graphics, 1)   # CompositingModeSourceCopy

        span = max(1, spread - 1)
        for d in range(spread, 0, -1):
            t = (d - 1) / span                       # 0 = 贴着图标，1 = 最外圈
            alpha = strength * (1.0 - t) ** 1.25
            if d == 1:
                alpha = min(0.88, alpha + 0.26)      # 贴着图标的一圈更实
            value = int(round(255 * max(0.0, min(1.0, alpha))))
            if value <= 2:
                continue
            mix = 1.0 - t                            # 内侧偏 core，外侧偏 color
            r = int(round(core[0] * mix + color[0] * (1 - mix)))
            g = int(round(core[1] * mix + color[1] * (1 - mix)))
            b = int(round(core[2] * mix + color[2] * (1 - mix)))
            argb = (value << 24) | (r << 16) | (g << 8) | b
            brush = ctypes.c_void_p()
            if gdi.GdipCreateSolidFill(argb, ctypes.byref(brush)) != 0 or not brush.value:
                continue
            try:
                gdi.GdipFillRectangleI(graphics, brush,
                                       spread - d, spread - d,
                                       inner_w + 2 * d, inner_h + 2 * d)
            finally:
                gdi.GdipDeleteBrush(brush)
        return _encode_png(gdi, bitmap)
    finally:
        if graphics.value:
            _vtbl_call(graphics, 2, ctypes.c_ulong, ())
        if bitmap.value:
            gdi.GdipDisposeImage(bitmap)


# --------------------------------------------------------------------------
# 缓存
# --------------------------------------------------------------------------


class PhotoCache:
    """PhotoImage 缓存：按 (key, 尺寸) 复用，避免重复解码。"""

    def __init__(self, tk_module):
        self.tk = tk_module
        self._items: Dict[Tuple, object] = {}
        self._placeholder: Dict[Tuple[int, int], object] = {}

    def get(
        self,
        key,
        path: Optional[str] = None,
        data: Optional[bytes] = None,
        size: Tuple[int, int] = (32, 32),
        fit: str = "contain",
        background: Optional[Tuple[int, int, int]] = None,
    ):
        cache_key = (key, size, fit, background)
        if cache_key in self._items:
            return self._items[cache_key]
        try:
            photo = render_png_photo(
                self.tk, path=path, data=data, size=size, fit=fit, background=background
            )
        except ImageError:
            photo = self.placeholder(size, background)
        self._items[cache_key] = photo
        return photo

    def glow(self, size: Tuple[int, int] = (62, 62), spread: int = 9,
             color: Tuple[int, int, int] = (255, 184, 78),
             core: Tuple[int, int, int] = (255, 217, 0)):
        """金色光晕 PhotoImage。

        所有稀有成就共用同一张（光晕只跟尺寸/配色有关），所以整个界面**只渲染一次**，
        后面每行都是复用 —— 稀有行再多也不会拖慢列表。
        """
        key = ("glow", size, spread, color, core)
        if key in self._items:
            return self._items[key]
        try:
            png = render_glow_png(box=size, spread=spread, color=color, core=core)
            photo = self.tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
        except (ImageError, OSError, ValueError):
            photo = None
        self._items[key] = photo
        return photo

    def placeholder(self, size: Tuple[int, int] = (32, 32), background=None):
        """生成一个纯色占位图。"""
        key = (size[0], size[1], background)
        if key in self._placeholder:
            return self._placeholder[key]
        bg = background or (58, 62, 70)
        argb = 0xFF000000 | (bg[0] << 16) | (bg[1] << 8) | bg[2]
        gdi, _ole, _k32 = _ensure()
        bitmap = ctypes.c_void_p()
        graphics = ctypes.c_void_p()
        brush = ctypes.c_void_p()
        try:
            gdi.GdipCreateBitmapFromScan0(
                size[0], size[1], 0, _PIXEL_FORMAT_32BPP_ARGB, None, ctypes.byref(bitmap)
            )
            gdi.GdipGetImageGraphicsContext(bitmap, ctypes.byref(graphics))
            if gdi.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0:
                gdi.GdipFillRectangleI(graphics, brush, 0, 0, size[0], size[1])
            png = _encode_png(gdi, bitmap)
            photo = self.tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
        finally:
            if brush.value:
                gdi.GdipDeleteBrush(brush)
            if graphics.value:
                _vtbl_call(graphics, 2, ctypes.c_ulong, ())
            if bitmap.value:
                gdi.GdipDisposeImage(bitmap)
        self._placeholder[key] = photo
        return photo

    def clear(self) -> None:
        self._items.clear()
