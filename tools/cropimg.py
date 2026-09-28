"""裁剪（并可放大）任意图片，用来 1:1 检查界面细节。

用法::

    python cropimg.py in.png x,y,w,h [out.png] [zoom]

GDI+ 只认内容不认扩展名，所以没有扩展名的附件路径也能直接读。
"""

import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import gdiimage  # noqa: E402

SRC = sys.argv[1]
X, Y, W, H = (int(v) for v in sys.argv[2].split(","))
OUT = sys.argv[3] if len(sys.argv) > 3 else "crop.png"
ZOOM = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0

gdi, _ole, _k32 = gdiimage._ensure()
gdi.GdipLoadImageFromFile.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
gdi.GdipLoadImageFromFile.restype = ctypes.c_int
gdi.GdipCloneBitmapAreaI.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
gdi.GdipCloneBitmapAreaI.restype = ctypes.c_int

src = ctypes.c_void_p()
status = gdi.GdipLoadImageFromFile(os.fspath(SRC), ctypes.byref(src))
if status != 0 or not src.value:
    raise SystemExit(f"读不到图片：{SRC}（GDI+ 状态 {status}）")

try:
    clone = ctypes.c_void_p()
    rc = gdi.GdipCloneBitmapAreaI(X, Y, W, H, 0x0026200A, src, ctypes.byref(clone))
    if rc != 0 or not clone.value:
        raise SystemExit(f"裁剪失败：状态 {rc}")
    try:
        png = gdiimage._encode_png(gdi, clone)
    finally:
        gdi.GdipDisposeImage(clone)
finally:
    gdi.GdipDisposeImage(src)

if ZOOM and ZOOM != 1.0:
    png = gdiimage.render_png(data=png, size=(int(W * ZOOM), int(H * ZOOM)), fit="contain")

with open(OUT, "wb") as fh:
    fh.write(png)
print(f"已保存 {OUT}（{len(png)} 字节，{W}x{H} ×{ZOOM:g}）")
