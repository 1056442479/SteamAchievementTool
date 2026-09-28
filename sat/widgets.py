"""可复用的自绘控件。

* ``CheckBox`` —— 自绘复选框（原生 tk.Checkbutton 在高分屏上又小又糊）
* ``DataTable`` —— 仿 web 后台的数据表格：表头带全选、列可排序、行内可放操作按钮、支持多选

tkinter 的 ``ttk.Treeview`` 没法在行内放真正的按钮，也没法在表头放复选框，
所以这里用 Frame + Grid 自己拼一个；行数不多（备份通常几十条以内），性能足够。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

__all__ = ["CheckBox", "HeaderCheckBox", "Column", "DataTable", "RowButton",
           "RoundedButton", "ProgressBar", "PopupMenu", "rounded_rect",
           "rounded_rect_outline"]


def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                 radius: float, **kwargs):
    """在 Canvas 上画一个圆角矩形（填充用）。

    用 ``create_polygon`` + ``smooth=True`` 实现——四个角各给一个重复点，
    样条就会把它抹圆。这是 Tk 里最省事又好看的做法。

    ⚠️ **不要用它的 ``outline`` 画边框**：平滑多边形的描边和填充走的是两条
    不同的样条，边框会被填充盖掉一段、露出来一段，看上去断断续续。
    要边框请用 :func:`rounded_rect_outline`。
    """
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1,
        x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2,
        x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=16, **kwargs)


def rounded_rect_outline(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                         radius: float, color: str, width: int = 1) -> None:
    """画圆角矩形的**边框**：四条直线 + 四段圆弧。

    直线和圆弧都是精确几何图形，不像平滑多边形那样边缘会起伏，
    所以边框是连续的一条，不会出现一段一段的虚线。
    """
    w = max(1, int(width))
    x1, y1, x2, y2 = [float(v) for v in (x1, y1, x2, y2)]
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r < 1.0:
        canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=w)
        return
    # 直线段略微伸进圆弧里 1px，保证接缝处不留毛刺
    canvas.create_line(x1 + r - 1, y1, x2 - r + 1, y1, fill=color, width=w)
    canvas.create_line(x2, y1 + r - 1, x2, y2 - r + 1, fill=color, width=w)
    canvas.create_line(x2 - r + 1, y2, x1 + r - 1, y2, fill=color, width=w)
    canvas.create_line(x1, y2 - r + 1, x1, y1 + r - 1, fill=color, width=w)
    d = 2 * r
    canvas.create_arc(x1, y1, x1 + d, y1 + d, start=90, extent=90,
                      style="arc", outline=color, width=w)
    canvas.create_arc(x2 - d, y1, x2, y1 + d, start=0, extent=90,
                      style="arc", outline=color, width=w)
    canvas.create_arc(x2 - d, y2 - d, x2, y2, start=270, extent=90,
                      style="arc", outline=color, width=w)
    canvas.create_arc(x1, y2 - d, x1 + d, y2, start=180, extent=90,
                      style="arc", outline=color, width=w)


class RoundedButton(tk.Canvas):
    """圆角按钮。

    原生 ``tk.Button`` 在 Windows 上永远是直角，这里用 Canvas 自绘。
    为了能替换掉原来的按钮，特意实现了 ``configure(text=...)`` / ``cget("text")``
    / ``configure(state=...)`` 这些常用接口。
    """

    def __init__(self, master, text: str = "", command: Optional[Callable] = None,
                 bg: str = "#1e2632", fg: str = "#e6edf7", hover_bg: str = "#252f3d",
                 border: str = "", radius: int = 8, padx: int = 14, pady: int = 7,
                 font=None, state: str = "normal", width: Optional[int] = None,
                 menu: Optional[tk.Menu] = None, hover_fg: str = "",
                 hover_border: str = "", active_bg: str = "", active_fg: str = "",
                 active_border: str = "", disabled_bg: str = "#161c25",
                 disabled_fg: str = "#4a5666", disabled_border: str = "#28313d",
                 border_width: int = 1, **kwargs):
        self._text = text
        self._fg = fg
        self._bg = bg
        self._hover_bg = hover_bg
        self._hover_fg = hover_fg
        self._hover_border = hover_border
        self._active_bg = active_bg
        self._active_fg = active_fg
        self._active_border = active_border
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._disabled_border = disabled_border
        self._border = border
        self._border_width = max(1, int(border_width))
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._font = font
        self._state = state
        self._command = command
        self._menu = menu
        self._hover = False
        self._pressed = False
        self._fixed_width = width

        self._tkfont = tkfont.Font(font=font) if font else tkfont.nametofont("TkDefaultFont")
        w, h = self._measure()
        super().__init__(master, width=w, height=h, bg=kwargs.pop("canvas_bg", bg),
                         highlightthickness=0, bd=0, **kwargs)
        self.configure(cursor="hand2" if state == "normal" else "arrow")
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._draw()

    # -- 尺寸 --------------------------------------------------------------

    def _measure(self):
        text_w = self._tkfont.measure(self._text or " ")
        text_h = self._tkfont.metrics("linespace")
        w = (self._fixed_width * self._tkfont.measure("0")) if self._fixed_width else \
            (text_w + self._padx * 2)
        return max(12, w), max(12, text_h + self._pady * 2)

    def _resize_if_needed(self):
        w, h = self._measure()
        if int(self["width"]) != w or int(self["height"]) != h:
            super().configure(width=w, height=h)

    # -- 绘制 --------------------------------------------------------------

    def _draw(self):
        self.delete("all")
        w = int(self["width"])
        h = int(self["height"])
        if self._state == "disabled":
            bg, fg = self._disabled_bg, self._disabled_fg
            border = self._disabled_border
        elif self._pressed:
            bg = self._active_bg or self._hover_bg
            fg = self._active_fg or self._hover_fg or self._fg
            border = self._active_border or self._hover_border or self._border
        elif self._hover:
            bg, fg = self._hover_bg, (self._hover_fg or self._fg)
            border = self._hover_border or self._border
        else:
            bg, fg, border = self._bg, self._fg, self._border

        self._draw_body(w, h, bg, border)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)

    def _draw_body(self, w: int, h: int, bg: str, border: str):
        """画按钮底板：平滑多边形做填充，直线 + 圆弧做边框。

        ⚠️ 边框绝对不能用 ``create_polygon(..., outline=..., smooth=True)``，
        也不能用「外圈实心 + 内圈实心」两层 —— 两条平滑样条不是等距曲线，
        1px 的环在某些位置宽度会变成 0，看起来就是**一段一段的虚线**。
        这里用精确几何的直线 + ``create_arc`` 描边，边框连续。
        """
        rounded_rect(self, 0.0, 0.0, float(w), float(h), self._radius,
                     fill=bg, outline=bg)
        if border:
            half = max(1, self._border_width)
            rounded_rect_outline(self, half, half, w - half, h - half,
                                 self._radius, border, self._border_width)

    # -- 交互 --------------------------------------------------------------

    def _on_enter(self, _e=None):
        self._hover = True
        self._draw()

    def _on_leave(self, _e=None):
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _e=None):
        if self._state == "disabled":
            return
        self._pressed = True
        self._draw()

    def _on_release(self, event=None):
        if self._state == "disabled":
            return
        was = self._pressed
        self._pressed = False
        self._draw()
        if not was:
            return
        if self._menu is not None:
            try:
                self._menu.tk_popup(self.winfo_rootx(),
                                    self.winfo_rooty() + self.winfo_height())
            finally:
                self._menu.grab_release()
            return
        if self._command:
            self._command()

    # -- 兼容 tk.Button 的常用接口 -----------------------------------------

    def configure(self, cnf=None, **kw):
        redraw = False
        if "text" in kw:
            self._text = kw.pop("text")
            redraw = True
        if "state" in kw:
            self._state = kw.pop("state")
            self.configure(cursor="hand2" if self._state == "normal" else "arrow")
            redraw = True
        for key, attr in (("fg", "_fg"), ("bg", "_bg"), ("border", "_border"),
                          ("border_width", "_border_width"),
                          ("hover_bg", "_hover_bg"), ("hover_fg", "_hover_fg"),
                          ("hover_border", "_hover_border"),
                          ("active_bg", "_active_bg"), ("active_fg", "_active_fg"),
                          ("active_border", "_active_border"),
                          ("disabled_bg", "_disabled_bg"), ("disabled_fg", "_disabled_fg"),
                          ("disabled_border", "_disabled_border")):
            if key in kw:
                setattr(self, attr, kw.pop(key))
                redraw = True
        if "command" in kw:
            self._command = kw.pop("command")
        if "menu" in kw:
            self._menu = kw.pop("menu")
        if "font" in kw:
            self._font = kw.pop("font")
            self._tkfont = tkfont.Font(font=self._font) if self._font \
                else tkfont.nametofont("TkDefaultFont")
            redraw = True
        if kw:
            super().configure(**kw)
        if cnf:
            super().configure(cnf)
        if redraw:
            self._resize_if_needed()
            self._draw()
        return None

    config = configure

    def cget(self, key):
        if key == "text":
            return self._text
        if key == "state":
            return self._state
        if key == "fg":
            return self._fg
        if key == "bg":
            return self._bg
        if key == "border":
            return self._border
        if key == "hover_bg":
            return self._hover_bg
        if key == "radius":
            return self._radius
        if key == "menu":
            return self._menu
        if key == "command":
            return self._command
        return super().cget(key)

    def invoke(self):
        if self._state != "disabled" and self._command:
            self._command()


class PopupMenu(tk.Toplevel):
    """自绘的深色弹出菜单（下拉 / 右键）。

    原生 ``tk.Menu`` 在 Windows 上永远带一圈浅色 3D 边框和高光，跟深色主题格格不入；
    这里用 ``Toplevel`` + ``Canvas`` 自己画：圆角、细边框、悬停高亮、分隔线、禁用灰化。

    items 每项形如::

        {"label": "打开安装目录", "command": callable, "enabled": True}
        {"separator": True}
    """

    _current: Optional["PopupMenu"] = None      # 当前打开的菜单（同时只允许一个）

    def __init__(self, master, items, font=None, bg: str = "#1e2632",
                 border: str = "#39465a", hover: str = "#26436b", fg: str = "#dbe4f0",
                 disabled_fg: str = "#66748c", accent: str = "#409eff",
                 radius: int = 8, min_width: int = 150, pad_x: int = 14,
                 row_h: int = 30, on_close=None, **kwargs):
        super().__init__(master, **kwargs)
        self.withdraw()
        self.overrideredirect(True)
        self.items = list(items)
        self.bg, self.border, self.hover, self.fg = bg, border, hover, fg
        self.disabled_fg, self.accent = disabled_fg, accent
        self.radius, self.pad_x, self.row_h = radius, pad_x, row_h
        self.on_close = on_close
        self._hover_index = -1
        self._closed = False

        self.font = tkfont.Font(font=font) if font else tkfont.nametofont("TkDefaultFont")
        height = 2 * 6 + sum(9 if it.get("separator") else self.row_h for it in self.items)
        width = min_width
        for it in self.items:
            if it.get("separator"):
                continue
            width = max(width, self.font.measure(it.get("label", "")) + self.pad_x * 2 + 26)

        self.configure(bg=bg)
        self.canvas = tk.Canvas(self, width=width, height=height, bg=bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self._menu_w, self._menu_h = width, height
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Button-1>", self._on_click)
        # 点菜单外面 / 按 Esc 都要能关掉。overrideredirect 的窗口拿不到焦点，
        # 所以必须靠 grab 把点击收过来自己判断，光靠 <FocusOut> 是关不掉的。
        self.bind("<Button-1>", self._on_outside_click, add="+")
        self.bind("<ButtonRelease-1>", self._on_outside_release, add="+")
        self.bind("<Button-3>", self._on_outside_right, add="+")
        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<FocusOut>", lambda _e: self.close())
        self._draw()

    # -- 绘制 --------------------------------------------------------------

    def _row_ranges(self):
        """返回 [(索引, y1, y2)]，分隔线也算一行。"""
        out = []
        y = 6
        for index, item in enumerate(self.items):
            h = 9 if item.get("separator") else self.row_h
            out.append((index, y, y + h))
            y += h
        return out

    def _draw(self):
        self.canvas.delete("all")
        rounded_rect(self.canvas, 0.5, 0.5, self._menu_w - 0.5, self._menu_h - 0.5, self.radius,
                     fill=self.bg, outline=self.bg)
        rounded_rect_outline(self.canvas, 0.5, 0.5, self._menu_w - 0.5, self._menu_h - 0.5,
                             self.radius, self.border, 1)
        for index, y1, y2 in self._row_ranges():
            item = self.items[index]
            if item.get("separator"):
                self.canvas.create_line(self.pad_x, (y1 + y2) / 2, self._menu_w - self.pad_x,
                                        (y1 + y2) / 2, fill=self.border)
                continue
            enabled = item.get("enabled", True) and bool(item.get("command"))
            if index == self._hover_index and enabled:
                rounded_rect(self.canvas, 4, y1 + 1, self._menu_w - 4, y2 - 1, max(2, self.radius - 3),
                             fill=self.hover, outline=self.hover)
            fill = self.fg if enabled else self.disabled_fg
            text = item.get("label", "")
            if item.get("checked"):
                self.canvas.create_text(self.pad_x - 2, (y1 + y2) / 2, text="✓",
                                        anchor="w", fill=self.accent, font=self.font)
            self.canvas.create_text(self.pad_x + 10, (y1 + y2) / 2, text=text, anchor="w",
                                    fill=fill, font=self.font)

    # -- 交互 --------------------------------------------------------------

    def _on_motion(self, event):
        index = self._index_at(event.y)
        if index != self._hover_index:
            self._hover_index = index
            self._draw()
        item = self.items[index] if index is not None else {}
        cursor = "hand2" if item.get("command") and item.get("enabled", True) else "arrow"
        self.canvas.configure(cursor=cursor)

    def _index_at(self, y):
        for index, y1, y2 in self._row_ranges():
            if y1 <= y < y2 and not self.items[index].get("separator"):
                return index
        return None

    def _on_click(self, event):
        index = self._index_at(event.y)
        if index is None:
            self.close()
            return
        item = self.items[index]
        if item.get("enabled", True) and item.get("command"):
            self.close()
            item["command"]()
        else:
            self.close()

    def _inside(self, event) -> bool:
        x = event.x_root - self.winfo_rootx()
        y = event.y_root - self.winfo_rooty()
        return 0 <= x <= self._menu_w and 0 <= y <= self._menu_h

    def _on_outside_click(self, event):
        """grab 会把应用内其它地方的点击也送到这里 —— 落在菜单外就关掉。"""
        if not self._inside(event):
            self.close()

    def _on_outside_release(self, event):
        if not self._inside(event):
            self.close()

    def _on_outside_right(self, event):
        """菜单开着的时候又在别处右键：先关掉，再把这次右键补发给指针底下的控件。

        grab 会把右键也送到菜单窗口上，不补发的话，用户右键另一个游戏时
        只会把菜单关掉、看不到新游戏的菜单。
        """
        x_root, y_root = event.x_root, event.y_root
        inside = self._inside(event)
        self.close()
        if inside:
            return
        master = self.master

        def replay():
            try:
                target = self.winfo_containing(x_root, y_root)
            except tk.TclError:
                return
            if target is None:
                return
            try:
                target.event_generate("<Button-3>", when="now",
                                      x=x_root - target.winfo_rootx(),
                                      y=y_root - target.winfo_rooty(),
                                      x_root=x_root, y_root=y_root)
            except tk.TclError:
                pass

        try:
            master.after(10, replay)
        except (tk.TclError, AttributeError):
            pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        if PopupMenu._current is self:
            PopupMenu._current = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        if self.on_close:
            self.on_close()
        self.destroy()

    # -- 弹出 --------------------------------------------------------------

    def popup(self, x: int, y: int):
        """在屏幕坐标 (x, y) 弹出；超出屏幕会自动往回收。"""
        # 同一时间只允许一个菜单：先关掉上一个，否则两个窗口会互相抢 grab
        if PopupMenu._current is not None and PopupMenu._current is not self:
            PopupMenu._current.close()
        PopupMenu._current = self
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, min(int(x), sw - self._menu_w - 4))
        y = max(0, min(int(y), sh - self._menu_h - 4))
        self.geometry(f"{self._menu_w}x{self._menu_h}+{x}+{y}")
        self.deiconify()
        self.lift()
        try:
            self.grab_set()
            self.focus_force()
        except tk.TclError:
            pass
        return self


def _mix(color_a: str, color_b: str, t: float) -> str:
    """两个 #rrggbb 之间线性插值（Tk 没有原生渐变，只能自己一列一列画）。"""
    t = max(0.0, min(1.0, t))
    try:
        a = tuple(int(color_a[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(color_b[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, IndexError):
        return color_a
    return "#" + "".join(f"{int(round(a[i] + (b[i] - a[i]) * t)):02x}" for i in range(3))


class ProgressBar(tk.Canvas):
    """圆角渐变进度条，文字直接显示在条子中间。

    * ``set(value, text)`` 会**平滑动画**到目标值，而不是硬跳
    * ``start_pulse()`` / ``stop_pulse()`` 用于长度未知的等待（来回跑一段高亮）
    * ``gradient=(起色, 终色)`` 时填充是横向渐变（Tk 没有原生渐变，逐列插值画出来）
    """

    def __init__(self, master, track: str = "#252f3d", fill: str = "#4c8bf5",
                 fill_light: str = "#7fb2ff", bg: str = "#161c25",
                 height: int = 10, radius: int = 5, font=None, show_text: bool = True,
                 text_color: str = "#8b98ad", text_on_fill: str = "#ffffff",
                 gradient=None, **kwargs):
        super().__init__(master, height=height, bg=bg, highlightthickness=0, bd=0, **kwargs)
        self.track = track
        self.fill = fill
        self.fill_light = fill_light
        self.gradient = tuple(gradient) if gradient else None
        self.radius = radius
        self.font = font
        self.show_text = show_text
        self.text_color = text_color
        self.text_on_fill = text_on_fill
        self._value = 0.0
        self._target = 0.0
        self._label = ""
        self._anim_job = None
        self._pulse_job = None
        self._pulse_pos = 0.0
        self._pulse_dir = 1
        self.bind("<Configure>", lambda _e: self._draw())

    # -- 数值 --------------------------------------------------------------

    def set(self, value: float, text: Optional[str] = None):
        self.stop_pulse()
        self._target = max(0.0, min(100.0, float(value)))
        if text is not None:
            self._label = text
        self._animate()

    def reset(self):
        self.stop_pulse()
        self._value = self._target = 0.0
        self._label = ""
        self._draw()

    def _animate(self):
        # 注意：不能拿 self._anim_job is not None 当「已经在动」的判据 ——
        # after 回调触发时这个 id 仍然挂着，于是动画走一步就自我阻塞，
        # 进度条会停在某个值上再也不动。这里改成每次先取消旧任务再重排。
        self._cancel_anim()
        step = max(0.8, abs(self._target - self._value) * 0.28)
        if abs(self._target - self._value) <= step:
            self._value = self._target
            self._draw()
            return
        self._value += step if self._target > self._value else -step
        self._draw()
        self._anim_job = self.after(16, self._animate)

    def _cancel_anim(self):
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except (tk.TclError, ValueError):
                pass
            self._anim_job = None

    # -- 不确定态 ----------------------------------------------------------

    def start_pulse(self, text: str = ""):
        self._label = text or self._label
        if self._pulse_job is not None:
            return
        self._pulse_pos = 0.0
        self._pulse_dir = 1
        self._pulse_tick()

    def stop_pulse(self):
        if self._pulse_job is not None:
            try:
                self.after_cancel(self._pulse_job)
            except (tk.TclError, ValueError):
                pass
            self._pulse_job = None
        self._cancel_anim()

    def _pulse_tick(self):
        self._pulse_pos += 0.022 * self._pulse_dir
        if self._pulse_pos >= 1.0:
            self._pulse_pos, self._pulse_dir = 1.0, -1
        elif self._pulse_pos <= 0.0:
            self._pulse_pos, self._pulse_dir = 0.0, 1
        self._draw()
        self._pulse_job = self.after(16, self._pulse_tick)

    # -- 绘制 --------------------------------------------------------------

    def _draw(self):
        self.delete("all")
        w = max(1, self.winfo_width())
        h = max(1, self.winfo_height())
        radius = h / 2.0                     # 胶囊形，和 Element 一致
        rounded_rect(self, 0, 0, w, h, radius, fill=self.track, outline=self.track)

        filled_to = 0.0
        if self._pulse_job is not None:
            seg = w * 0.30
            x = self._pulse_pos * (w - seg)
            filled_to = min(w - 1, x + seg)
            self._draw_fill(max(1.0, x), filled_to, h, radius)
        elif self._value > 0:
            filled_to = max(h, w * self._value / 100.0)
            self._draw_fill(0.0, filled_to, h, radius)

        if self.show_text and self._label:
            # Element 的 text-inside 做法：文字贴在填充区域右端（白字）；
            # 填充还太短放不下时，退到整条的最右边用浅灰字，别把字挤没了
            font = tkfont.Font(font=self.font, root=self)
            text_w = font.measure(self._label)
            pad = max(6, int(h / 3))
            if filled_to >= text_w + pad * 2:
                self.create_text(filled_to - pad, h / 2, text=self._label, anchor="e",
                                 fill=self.text_on_fill, font=self.font)
            else:
                self.create_text(w - pad, h / 2, text=self._label, anchor="e",
                                 fill=self.text_color, font=self.font)

    def _draw_fill(self, x1: float, x2: float, h: int, radius: float):
        """画填充：整条圆角底 + 逐列渐变 + 右端圆角补色。

        不加任何高光描边 —— 之前那条 ``fill_light`` 细线在深色底上就是一条白边，
        很脏；科技感靠蓝→青的横向渐变来出。
        """
        if x2 - x1 < 2:
            return
        start, end = self.gradient or (self.fill, self.fill)
        rounded_rect(self, x1, 0, x2, h, radius, fill=start, outline=start)
        if start == end or x2 - x1 <= 2 * radius:
            return
        span = max(1.0, x2 - x1 - 2 * radius)
        strips = max(12, min(96, int(span / 3) + 1))
        step = span / strips
        for i in range(strips + 1):
            color = _mix(start, end, i / strips)
            self.create_line(x1 + radius + i * step, 0.5, x1 + radius + i * step, h - 0.5,
                             fill=color)
        # 末端圆角用渐变的收尾色重画一遍，免得被方角切掉
        rounded_rect(self, max(x1, x2 - 2 * radius), 0, x2, h, radius,
                     fill=end, outline=end)



# --------------------------------------------------------------------------
# 复选框
# --------------------------------------------------------------------------


class CheckBox(tk.Canvas):
    def __init__(self, master, variable: tk.BooleanVar, command: Optional[Callable] = None,
                 size: int = 22, bg: str = "#161c25", enabled: bool = True,
                 accent: str = "#4c8bf5", border: str = "#7e8ea6",
                 fill_off: str = "#1a222c", fill_hover: str = "#252f3d",
                 mark: str = "#ffffff", **kwargs):
        super().__init__(master, width=size, height=size, bg=bg, highlightthickness=0,
                         bd=0, cursor="hand2" if enabled else "arrow", **kwargs)
        self.variable = variable
        self.command = command
        self.size = size
        self.enabled = enabled
        self.accent = accent
        self.border = border
        self.fill_off = fill_off
        self.fill_hover = fill_hover
        self.mark = mark
        self._hover = False
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.variable.trace_add("write", lambda *_: self._draw())
        self._draw()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def _set_hover(self, value: bool):
        self._hover = value
        self._draw()

    def _on_click(self, _event=None):
        if not self.enabled:
            return
        self.variable.set(not bool(self.variable.get()))
        if self.command:
            self.command()

    def _draw(self):
        self.delete("all")
        s = self.size
        pad = max(1, round(s * 0.09))
        checked = bool(self.variable.get())
        if not self.enabled:
            outline, fill, mark = "#5d6b7e", "#252f3d", "#8593a8"
        elif checked:
            outline = fill = self.accent
            mark = self.mark
        else:
            outline = self.accent if self._hover else self.border
            fill = self.fill_hover if self._hover else self.fill_off
            mark = ""
        self.create_rectangle(pad, pad, s - pad, s - pad, outline=outline, fill=fill,
                              width=max(1, round(s * 0.09)))
        if checked:
            self.create_line(s * 0.28, s * 0.52, s * 0.45, s * 0.70, s * 0.75, s * 0.32,
                             fill=mark, width=max(1.5, s * 0.11),
                             capstyle="round", joinstyle="round")


class HeaderCheckBox(CheckBox):
    """表头用的三态复选框：全选 / 全不选 / 部分选中。"""

    def __init__(self, master, command: Optional[Callable] = None, **kwargs):
        self._partial = False
        self.var = tk.BooleanVar(value=False)
        super().__init__(master, self.var, command=command, **kwargs)

    def set_state(self, checked: bool, partial: bool = False):
        self._partial = partial and not checked
        if bool(self.var.get()) != bool(checked):
            self.var.set(bool(checked))
        else:
            self._draw()

    def _draw(self):
        super()._draw()
        if not self._partial:
            return
        s = self.size
        self.create_rectangle(s * 0.28, s * 0.44, s * 0.72, s * 0.56,
                              outline=self.accent, fill=self.accent)


# --------------------------------------------------------------------------
# 表格
# --------------------------------------------------------------------------


@dataclass
class Column:
    key: str
    title: str
    width: int
    anchor: str = "w"          # w / e / center
    sortable: bool = False
    stretch: bool = False
    padx: int = 8


@dataclass
class RowButton:
    text: str
    command: Callable[[], None]
    kind: str = "ghost"        # primary / danger / ok / ghost
    enabled: bool = True


class _RowTip:
    """表格里的极简悬浮提示：文字被省略号截断时，浮起来显示完整内容。"""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self.tip: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event=None):
        if self.tip is not None or not self.text:
            return
        try:
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.attributes("-topmost", True)
            self.tip.wm_geometry(
                f"+{self.widget.winfo_rootx() + 10}"
                f"+{self.widget.winfo_rooty() + self.widget.winfo_height() + 2}")
            tk.Label(self.tip, text=self.text, bg="#1e2632", fg="#e6edf7",
                     font=("Microsoft YaHei UI", -12), padx=8, pady=4,
                     highlightthickness=1, highlightbackground="#39465a",
                     justify="left").pack()
        except tk.TclError:
            self.tip = None

    def _hide(self, _event=None):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class DataTable(tk.Frame):
    """仿 web 后台的数据表格。

    rows 里每一项形如::

        {
          "key": 唯一标识,
          "cells": {列key: 文本},
          "fg": 文字颜色（可选）,
          "checked": 是否勾选,
          "actions": [RowButton, ...],     # 渲染在最后一列
          "tooltip": 悬浮文字（可选，默认不挂）,
        }
    """

    def __init__(self, master, columns: Sequence[Column], bg: str, header_bg: str,
                 border: str, text_color: str, muted: str, sel_bg: str,
                 row_height: int = 34, visible_rows: int = 6,
                 on_change: Optional[Callable[[], None]] = None,
                 on_sort: Optional[Callable[[str, bool], None]] = None,
                 checkable: bool = True, font=None, small_font=None,
                 button_factory: Optional[Callable] = None):
        super().__init__(master, bg=bg)
        self.columns = list(columns)
        self.bg = bg
        self.header_bg = header_bg
        self.border = border
        self.text_color = text_color
        self.muted = muted
        self.sel_bg = sel_bg
        self.row_height = row_height
        self.on_change = on_change
        self.on_sort = on_sort
        self.checkable = checkable
        self.font = font
        self.small_font = small_font
        self.button_factory = button_factory

        self.rows: List[dict] = []
        self.widgets: List[dict] = []
        self.sort_key: Optional[str] = None
        self.sort_reverse = False
        self._vars: Dict[object, tk.BooleanVar] = {}

        # ---- 表头 ----
        header_wrap = tk.Frame(self, bg=border)
        header_wrap.pack(fill="x")
        self.header = tk.Frame(header_wrap, bg=header_bg)
        self.header.pack(fill="x", padx=1, pady=1)
        self._configure_columns(self.header)

        col = 0
        self.header_check: Optional[HeaderCheckBox] = None
        if checkable:
            cell = tk.Frame(self.header, bg=header_bg)
            cell.grid(row=0, column=0, sticky="nsew")
            self.header_check = HeaderCheckBox(cell, command=self._on_header_check,
                                               size=max(14, round(row_height * 0.5)),
                                               bg=header_bg, fill_off=header_bg,
                                               fill_hover="#252f3d")
            self.header_check.pack(padx=6, pady=6)
            col = 1

        self.head_labels: Dict[str, tk.Label] = {}
        for column in self.columns:
            label = tk.Label(
                self.header, text=column.title, bg=header_bg, fg=muted,
                font=small_font, anchor=self._anchor(column.anchor),
                padx=column.padx, cursor="hand2" if column.sortable else "arrow",
            )
            label.grid(row=0, column=col, sticky="nsew")
            if column.sortable:
                label.bind("<Button-1>", lambda _e, k=column.key: self.toggle_sort(k))
            self.head_labels[column.key] = label
            col += 1

        # ---- 表体 ----
        body_wrap = tk.Frame(self, bg=border)
        body_wrap.pack(fill="both", expand=True)
        inner_wrap = tk.Frame(body_wrap, bg=bg)
        inner_wrap.pack(fill="both", expand=True, padx=1, pady=(0, 1))

        self.canvas = tk.Canvas(inner_wrap, bg=bg, highlightthickness=0, bd=0,
                                height=row_height * visible_rows)
        self.vsb = ttk.Scrollbar(inner_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")

        self.host = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window((0, 0), window=self.host, anchor="nw")
        self.host.bind("<Configure>", lambda _e: self._sync_scroll())
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

        self.empty_label = tk.Label(self.host, text="", bg=bg, fg=muted, font=font)

    # -- 内部 --------------------------------------------------------------

    @staticmethod
    def _anchor(value: str) -> str:
        return {"w": "w", "e": "e", "center": "center"}.get(value, "w")

    def _configure_columns(self, frame: tk.Frame):
        offset = 1 if self.checkable else 0
        for index, column in enumerate(self.columns):
            frame.grid_columnconfigure(index + offset, minsize=column.width,
                                       weight=1 if column.stretch else 0)
        if self.checkable:
            frame.grid_columnconfigure(0, minsize=self.row_height + 6, weight=0)

    def _wheel(self, event):
        try:
            self.canvas.yview_scroll(int(-event.delta / 120), "units")
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self._window, width=event.width)
        self._sync_scroll()

    # -- 文字裁剪（长名字不能撑开列） ---------------------------------------

    def _cell_font(self):
        if getattr(self, "_font_obj", None) is None:
            try:
                self._font_obj = tkfont.Font(font=self.font, root=self)
            except tk.TclError:
                self._font_obj = tkfont.nametofont("TkDefaultFont")
        return self._font_obj

    @staticmethod
    def _fit_text(text: str, font, max_px: int) -> str:
        """超出宽度就截断并加省略号（配合悬浮提示看全名）。"""
        if not text or font.measure(text) <= max_px:
            return text
        ellipsis = "…"
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if font.measure(text[:mid] + ellipsis) <= max_px:
                low = mid
            else:
                high = mid - 1
        return text[:low] + ellipsis if low else ellipsis

    # -- 数据 --------------------------------------------------------------

    def _sync_scroll(self):
        """内容不够高就把滚动条藏起来（否则会出现「没沾满还能滚」的滑块）。"""
        height = max(1, self.canvas.winfo_height())
        width = max(1, self.canvas.winfo_width())
        if not self.rows:
            # 没有数据时锁死：空状态那点高度绝不能撑出滚动区
            self.canvas.configure(scrollregion=(0, 0, width, height))
            if self.vsb.winfo_ismapped():
                self.vsb.pack_forget()
            self.canvas.yview_moveto(0)
            return
        bbox = self.canvas.bbox("all")
        content = (bbox[3] - bbox[1]) if bbox else 0
        self.canvas.configure(scrollregion=(0, 0, width, max(content, height)))
        need = content > height + 1
        mapped = bool(self.vsb.winfo_ismapped())
        if need and not mapped:
            self.vsb.pack(side="right", fill="y")
        elif not need and mapped:
            self.vsb.pack_forget()
            try:
                self.canvas.yview_moveto(0)
            except tk.TclError:
                pass

    def set_rows(self, rows: Sequence[dict], empty_text: str = "暂无数据"):
        for child in self.host.winfo_children():
            child.destroy()
        self.widgets.clear()
        self._vars.clear()
        self.rows = list(rows)

        if not self.rows:
            self.empty_label = tk.Label(self.host, text=empty_text, bg=self.bg,
                                        fg=self.muted, font=self.font)
            self.empty_label.pack(pady=max(16, self.row_height))
            self._sync_header()
            self.after_idle(self._sync_scroll)
            if self.on_change:
                self.on_change()
            return

        for index, row in enumerate(self.rows):
            self._make_row(index, row)
        self.host.update_idletasks()
        self._sync_scroll()
        self._sync_header()
        if self.on_change:
            self.on_change()

    def _make_row(self, index: int, row: dict):
        bg = row.get("bg", self.bg)
        holder = tk.Frame(self.host, bg=self.border)
        holder.pack(fill="x")
        line = tk.Frame(holder, bg=bg)
        line.pack(fill="x", padx=1, pady=(0, 1))
        self._configure_columns(line)

        cells: List[tk.Widget] = []
        var: Optional[tk.BooleanVar] = None
        col = 0

        if self.checkable:
            cell = tk.Frame(line, bg=bg)
            cell.grid(row=0, column=0, sticky="nsew")
            var = tk.BooleanVar(value=bool(row.get("checked")))
            box = CheckBox(cell, var, command=self._on_row_check,
                           size=max(14, round(self.row_height * 0.5)), bg=bg,
                           fill_off=bg, fill_hover=bg, accent="#4c8bf5")
            box.pack(pady=max(4, self.row_height // 6))
            self._vars[row.get("key")] = var
            cells.append(cell)
            col = 1

        for column in self.columns:
            anchor = self._anchor(column.anchor)
            if column.key == "__actions__":
                cell = tk.Frame(line, bg=bg)
                cell.grid(row=0, column=col, sticky="nsew")
                inner = tk.Frame(cell, bg=bg)
                inner.pack(expand=True, padx=column.padx)
                for button in row.get("actions", []):
                    widget = self._make_button(inner, button, bg)
                    widget.pack(side="left", padx=2)
                cells.append(cell)
            else:
                full = str(row.get("cells", {}).get(column.key, ""))
                # 关键：把文字放进**固定尺寸的容器**里（grid_propagate(False)），
                # 容器尺寸由列宽决定，里面的文字再长也撑不开列 —— 表头才和内容对齐。
                # （只用 Label 的 width=字符数 是不行的：中文一个字的宽度约等于
                #   两个数字，按字符数算出来的宽度会超。）
                limit_px = max(24, int(column.width) - column.padx * 2 - 4)
                shown = self._fit_text(full, self._cell_font(), limit_px)
                holder = tk.Frame(line, bg=bg, width=int(column.width),
                                  height=int(self.row_height))
                holder.grid(row=0, column=col, sticky="nsew")
                holder.grid_propagate(False)
                label = tk.Label(holder, text=shown, bg=bg, fg=row.get("fg", self.text_color),
                                 font=self.font, anchor=anchor, padx=column.padx,
                                 justify="left")
                label.place(x=0, y=0, relwidth=1.0, relheight=1.0)
                if shown != full:
                    _RowTip(label, full)      # 鼠标悬浮显示完整名称
                cells.append(holder)
            col += 1

        self.widgets.append({"key": row.get("key"), "var": var, "line": line,
                             "cells": cells, "base_bg": bg,
                             "hover_bg": row.get("hover_bg", bg)})

        for widget in cells:
            widget.bind("<Enter>", lambda _e, i=index: self._hover(i, True), add="+")
            widget.bind("<Leave>", lambda _e, i=index: self._hover(i, False), add="+")
            widget.bind("<Double-1>", lambda _e, r=row: self._on_row_double(r), add="+")

    def _make_button(self, parent, spec: RowButton, bg: str):
        # 和主界面的 Element UI 按钮保持同一套语义色
        palette = {
            "primary": ("#409eff", "#ffffff"),
            "ok": ("#16281a", "#67c23a"),
            "danger": ("#2a1a1c", "#f56c6c"),
            "ghost": ("#1b2330", "#c9d4e3"),
        }.get(spec.kind, ("#1b2330", "#c9d4e3"))
        bg_color, fg_color = palette
        if not spec.enabled:
            bg_color, fg_color = "#1e2734", "#76839a"
        button = tk.Button(parent, text=spec.text, command=spec.command,
                           bg=bg_color, fg=fg_color, activebackground=bg_color,
                           activeforeground=fg_color, relief="flat", bd=0,
                           highlightthickness=0, padx=8, pady=2, cursor="hand2",
                           font=self.small_font,
                           state="normal" if spec.enabled else "disabled")
        return button

    def _on_row_double(self, row: dict):
        handler = row.get("on_double")
        if handler:
            handler()

    def _hover(self, index: int, entering: bool):
        if index >= len(self.widgets):
            return
        entry = self.widgets[index]
        color = entry["hover_bg"] if entering else entry["base_bg"]
        if color == entry["base_bg"] and not entering:
            color = entry["base_bg"]
        for widget in entry["cells"]:
            try:
                widget.configure(bg=color)
                for child in widget.winfo_children():
                    if not isinstance(child, tk.Button):
                        child.configure(bg=color)
            except tk.TclError:
                pass

    # -- 选择 --------------------------------------------------------------

    def _on_row_check(self):
        self._sync_header()
        if self.on_change:
            self.on_change()

    def _on_header_check(self):
        assert self.header_check is not None
        target = bool(self.header_check.var.get())
        for var in self._vars.values():
            var.set(target)
        self._sync_header()
        if self.on_change:
            self.on_change()

    def _sync_header(self):
        if self.header_check is None:
            return
        total = len(self._vars)
        checked = sum(1 for v in self._vars.values() if v.get())
        self.header_check.set_state(checked > 0 and checked == total, 0 < checked < total)

    def selected_keys(self) -> List[object]:
        return [key for key, var in self._vars.items() if var.get()]

    def selected_indices(self) -> List[int]:
        out = []
        for index, entry in enumerate(self.widgets):
            var = entry.get("var")
            if var is not None and var.get():
                out.append(index)
        return out

    def set_all_checked(self, checked: bool):
        for var in self._vars.values():
            var.set(checked)
        self._sync_header()
        if self.on_change:
            self.on_change()

    def invert_selection(self):
        for var in self._vars.values():
            var.set(not var.get())
        self._sync_header()
        if self.on_change:
            self.on_change()

    # -- 排序 --------------------------------------------------------------

    def toggle_sort(self, key: str):
        if self.sort_key == key:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_key = key
            self.sort_reverse = False
        self._update_sort_marks()
        if self.on_sort:
            self.on_sort(self.sort_key, self.sort_reverse)

    def _update_sort_marks(self):
        for column in self.columns:
            label = self.head_labels.get(column.key)
            if label is None or not column.sortable:
                continue
            suffix = ""
            if self.sort_key == column.key:
                suffix = "  ▼" if self.sort_reverse else "  ▲"
            label.configure(text=column.title + suffix,
                            fg=self.text_color if self.sort_key == column.key else self.muted)
