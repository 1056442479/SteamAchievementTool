"""tkinter 主界面。

整体按"专业后台"的思路排版：

* 顶部一条工具条（扫描 / 手动添加 / 批量探测 / 风险说明 / 语言 / 账号）
* 左侧游戏列表，右侧详情
* 详情里依次是：游戏头卡 → 风险结论 → **操作栏**（存档管理、重新探测，做得显眼）
  → 成就表格（表头一个复选框做全选）

高 DPI 屏幕（如 2560×1600 @150%）必须先开 DPI 感知再建窗口，否则系统会把窗口
位图拉伸导致发虚；所有像素尺寸统一走 ``App.px()`` 按缩放因子换算。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import struct
import subprocess
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable, Dict, List, Optional

from . import dpi, gdiimage, risk, riskdb, steam, steamapi, storedata
from . import appinfo as appinfo_mod
from . import heybox as heybox_mod
from . import icons as icons_mod
from . import rarity as rarity_mod
from . import saves as saves_mod
from .store import Store
from . import widgets
from .widgets import CheckBox, rounded_rect, rounded_rect_outline

# --------------------------------------------------------------------------
# 主题
# --------------------------------------------------------------------------

C = {
    "bg": "#0f141b",
    "panel": "#161c25",
    "panel2": "#1e2632",
    "panel3": "#252f3d",
    "border": "#2b3644",
    "border_soft": "#212a36",
    "text": "#e6edf7",
    "muted": "#8593a8",
    "dim": "#5d6b7e",
    "accent": "#4c8bf5",
    "accent_dark": "#2f5fa8",
    "ok": "#3ddc84",
    "ok_bg": "#11251a",
    "ok_border": "#1d4730",
    "ok_hover": "#173324",
    "bad": "#ff7a7a",
    "bad_bg": "#28151a",
    "bad_border": "#4d2028",
    "bad_hover": "#341b21",
    "warn": "#e0b341",
    "sel": "#243247",
}

# Element UI 语义色（配色/交互参考它的后台管理风格，深色底做了对应换算）
# https://element.eleme.cn/#/zh-CN/component/button
EL = {
    "primary": "#409eff",
    # 悬停/按下都往**深**里走：主按钮是白字，配浅蓝会看不清
    "primary_hover": "#2f7fd0",
    "primary_active": "#2a6cae",
    "success": "#67c23a",
    "success_hover": "#85ce61",
    "warning": "#e6a23c",
    "danger": "#f56c6c",
    "danger_hover": "#f78989",
    "danger_active": "#dd6161",
    "info": "#909399",
    # default 按钮：深色底的「白底描边」等价物
    "default_bg": "#1b2330",
    "default_border": "#4a5b70",
    "default_text": "#d4dded",
    "default_hover_bg": "#1b2c47",
    "default_hover_border": "#5b95d8",
    "default_hover_text": "#9ccbff",
    "plain_primary_bg": "#16273f",
    "plain_primary_border": "#3d76bb",
    "plain_primary_hover_bg": "#1e3555",
    "plain_success_bg": "#16281a",
    "plain_success_border": "#4d7f36",
    "plain_danger_bg": "#2a1a1c",
    "plain_danger_border": "#a55252",
    "disabled_bg": "#1e2734",
    "disabled_border": "#333f4f",
    "disabled_text": "#76839a",
    # 菜单 / 弹出层
    "menu_bg": "#1e2632",
    "menu_border": "#39465a",
    "menu_hover": "#26436b",
    "menu_text": "#dbe4f0",
}

# 成就文本固定用简体中文（界面上不再提供语言选择）
ACHIEVEMENT_LANGUAGE = "schinese"

# 系统 UI 字体名，在 App 初始化时填入
SYSTEM_FAMILY = ""


def pick_font(root: tk.Misc, size_px: int, bold: bool = False) -> tuple:
    """挑一个系统上存在的中文字体。

    字号用**像素**（Tk 里负值即像素），这样不受 ``tk scaling`` 二次放大影响，
    配合 DPI 缩放能做到所见即所得。
    """
    available = set(tkfont.families(root))
    for family in (SYSTEM_FAMILY, "Microsoft YaHei UI", "Microsoft YaHei",
                   "Segoe UI", "SimHei", "SimSun"):
        if family and family in available:
            return (family, -size_px, "bold") if bold else (family, -size_px)
    return ("TkDefaultFont", -size_px, "bold") if bold else ("TkDefaultFont", -size_px)


def sort_games(games: List["steam.SteamGame"]) -> List["steam.SteamGame"]:
    """游戏列表排序规则：

    1. 工具类（运行库等）永远排最后
    2. **完美通关的排最前**，组内**成就总数多的在前**
    3. 未完美的按**完成百分比**降序（同比例则成就数多的在前）
    4. 同档的**常玩的排前面**（游玩时长 → 最近玩过），再按名称
    5. 还没探测过的排最后，同样先看游玩时长
    """
    def key(game: "steam.SteamGame"):
        tool = 1 if game.is_tool else 0
        if not game.probed:
            group, first, second = 2, 0.0, 0.0
        elif game.perfect:
            group, first, second = 0, -float(game.total), 0.0
        else:
            group, first, second = 1, -game.completion, -float(game.total)
        return (tool, group, first, second,
                -int(game.playtime_minutes or 0), -int(game.last_played or 0),
                game.display_name.lower())

    return sorted(games, key=key)


def order_for_scan(games: List["steam.SteamGame"], store) -> List["steam.SteamGame"]:
    """决定**扫描顺序**（不是最终显示顺序）。

    优先级：已探测过的（有缓存，插进去就是完整信息）→ 玩得多的 → 最近玩过的 → 名称。
    这样一千多个游戏时，玩家真正在玩的那些会先出现在列表里。
    """
    def key(game: "steam.SteamGame"):
        cached = 0 if (not game.is_tool and store.get_probe(game.appid, ACHIEVEMENT_LANGUAGE)) else 1
        return (1 if game.is_tool else 0, cached,
                -int(game.playtime_minutes or 0), -int(game.last_played or 0),
                game.name.lower())

    return sorted(games, key=key)


def probe_targets(games, force: bool = False):
    """挑出「全部探测成就」需要处理的游戏（全成就的沿用缓存，不重复探测）。"""
    candidates = [g for g in games if not g.is_tool]
    if force:
        return candidates, []
    skipped = [g for g in candidates if g.probed and g.perfect]
    targets = [g for g in candidates if not (g.probed and g.perfect)]
    return targets, skipped


def filter_achievements(items, mode: str = "", only_locked: bool = False):
    """「成就筛选」下拉的过滤逻辑（纯函数，方便直接测）。

    mode 取 ``""`` 全部 / ``"locked"`` 未解锁 / ``"unlocked"`` 已解锁 / ``"rare"`` 稀有成就。

    「稀有」看的是**全球解锁率**（低于 10%），不看有没有解锁 —— 筛选是给你
    **浏览**用的，「我还没拿到的稀有成就」当然也算稀有成就，应该能筛出来。
    图标上的金色边框仍然只给「已解锁 且 稀有」的（那是 Steam 的规则）。
    """
    out = []
    for item in items:
        unlocked = bool(getattr(item, "unlocked", False))
        if only_locked and unlocked:
            continue
        if mode == "locked" and unlocked:
            continue
        if mode == "unlocked" and not unlocked:
            continue
        if mode == "rare" and not rarity_mod.is_rare_percent(
                getattr(item, "percent", None)):
            continue
        out.append(item)
    return out


# --------------------------------------------------------------------------
# 悬浮提示（只用于少量说明性控件，成就行不再挂）
# --------------------------------------------------------------------------


class HoverTip:
    _window: Optional[tk.Toplevel] = None
    _label: Optional[tk.Label] = None

    def __init__(self, widget: tk.Widget, text_provider: Callable[[], str]):
        self.widget = widget
        self.text_provider = text_provider
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    @classmethod
    def _ensure(cls, font):
        if cls._window is None or not cls._window.winfo_exists():
            cls._window = tk.Toplevel()
            cls._window.wm_overrideredirect(True)
            cls._window.attributes("-topmost", True)
            cls._window.withdraw()
            cls._label = tk.Label(cls._window, justify="left", background="#0b0f15",
                                  foreground=C["text"], relief="solid", borderwidth=1,
                                  padx=12, pady=9, font=font, wraplength=560)
            cls._label.pack()

    def _show(self, _event=None):
        text = (self.text_provider() or "").strip()
        if not text:
            return
        HoverTip._ensure(pick_font(self.widget, 13))
        window, label = HoverTip._window, HoverTip._label
        if window is None or label is None:
            return
        label.configure(text=text)
        window.update_idletasks()
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        needed = window.winfo_reqheight()
        if y + needed > window.winfo_screenheight() - 12:
            y = max(8, self.widget.winfo_rooty() - needed - 8)
        if x + window.winfo_reqwidth() > window.winfo_screenwidth() - 12:
            x = max(8, window.winfo_screenwidth() - window.winfo_reqwidth() - 16)
        window.wm_geometry(f"+{x}+{y}")
        window.deiconify()

    def _hide(self, _event=None):
        if HoverTip._window is not None and HoverTip._window.winfo_exists():
            HoverTip._window.withdraw()


# --------------------------------------------------------------------------
# 成就列表（纯 Canvas 自绘）
# --------------------------------------------------------------------------


class AchievementList(tk.Canvas):
    """自绘的成就列表。

    之前是「Canvas + 每个成就 8 个子控件」：快速拖动滚动条时子窗口重绘跟不上，
    会出现撕裂、行被压成一条缝之类的花屏；切换游戏也要创建几百个控件，很卡。
    这里改成纯 Canvas 绘制，而且**只画可见的那十几行**，滚动时重画这一屏：
    既快又不会花，几千个成就也不在话下。
    """

    def __init__(self, master, app, on_change=None, **kwargs):
        super().__init__(master, bg=C["panel"], highlightthickness=0, bd=0, **kwargs)
        self.app = app
        self.px = app.px
        self.on_change = on_change
        self.items: List[steamapi.Achievement] = []
        self.empty_text = "请先在左侧选择一个游戏"
        self.row_h = app.px(66)
        self.gap = app.px(4)
        self.hover = -1
        self.vsb = None
        self._fonts = {}
        # 每次滚动都落在一整行上，最上面那行就不会被切掉半个
        self.configure(yscrollincrement=self.step())
        self.bind("<Configure>", lambda _e: self.sync())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", lambda _e: self.bind_all("<MouseWheel>", self.app._on_wheel))
        self.bind("<Leave>", lambda _e: self.unbind_all("<MouseWheel>"), add="+")

    # -- 度量 --------------------------------------------------------------

    def font(self, spec) -> tkfont.Font:
        key = str(spec)
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(font=spec, root=self)
        return self._fonts[key]

    def step(self) -> int:
        return self.row_h + self.gap

    def _fit(self, spec, text: str, max_px: int) -> str:
        """把文字裁到指定宽度，超长用省略号。"""
        font = self.font(spec)
        if font.measure(text) <= max_px:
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

    def set_items(self, items, empty_text: str = "", keep_view: bool = False):
        self.items = list(items)
        self.empty_text = empty_text
        self.hover = -1
        if not keep_view:
            try:
                self.yview_moveto(0)
            except tk.TclError:
                pass
        self.sync()

    def sync(self):
        """重算滚动区域、决定要不要显示滚动条，然后重画。"""
        height = max(1, self.winfo_height())
        content = len(self.items) * self.step() if self.items else 0
        self.configure(scrollregion=(0, 0, max(1, self.winfo_width()), max(content, height)))
        if self.vsb is not None:
            need = content > height + 1
            mapped = bool(self.vsb.winfo_ismapped())
            if need and not mapped:
                self.vsb.pack(side="right", fill="y")
            elif not need and mapped:
                self.vsb.pack_forget()
                tk.Canvas.yview_moveto(self, 0.0)
        self.redraw()

    def visible_range(self):
        first = max(0, int(self.canvasy(0) // self.step()) - 1)
        count = int(max(1, self.winfo_height()) // self.step()) + 3
        return first, min(len(self.items), first + count)

    # -- 滚动：自己重画可见区域 -------------------------------------------

    def yview(self, *args):
        result = super().yview(*args)
        if args:
            self.redraw()
        return result

    def yview_scroll(self, number, what):
        super().yview_scroll(number, what)
        self.redraw()

    def yview_moveto(self, fraction):
        super().yview_moveto(fraction)
        self.redraw()

    # -- 绘制 --------------------------------------------------------------

    def redraw(self):
        self.delete("all")
        width = max(1, self.winfo_width())
        if not self.items:
            self.create_text(width / 2, self.px(120), text=self.empty_text or "暂无数据",
                             fill=C["muted"], font=self.app.f_body, justify="center",
                             anchor="n", width=max(120, width - self.px(60)))
            return
        x0, x1 = self.px(8), width - self.px(8)
        for index in range(*self.visible_range()):
            self._draw_row(index, x0, x1)

    def _draw_row(self, index: int, x0: int, x1: int):
        item = self.items[index]
        p = self.px
        y = index * self.step() + p(2)
        h = self.row_h
        unlocked = bool(item.unlocked)
        base = C["ok_bg"] if unlocked else C["bad_bg"]
        bg = (C["ok_hover"] if unlocked else C["bad_hover"]) if index == self.hover else base
        border = C["ok_border"] if unlocked else C["bad_border"]
        accent = C["ok"] if unlocked else C["bad"]

        radius = p(6)
        rounded_rect(self, x0, y, x1, y + h, radius, fill=bg, outline=bg)
        rounded_rect_outline(self, x0, y, x1, y + h, radius, border, 1)

        # 左侧状态色条
        rounded_rect(self, x0 + p(1), y + p(8), x0 + p(4), y + h - p(8), p(1),
                     fill=accent, outline=accent)

        # 复选框
        box = p(20)
        bx, by = x0 + p(14), y + (h - box) / 2
        selected = bool(item.selected)
        fill_on = C["accent"] if selected else bg
        rounded_rect(self, bx, by, bx + box, by + box, p(4), fill=fill_on, outline=fill_on)
        rounded_rect_outline(self, bx, by, bx + box, by + box, p(4),
                             C["accent"] if selected else "#7e8ea6", 1)
        if selected:
            self.create_line(bx + box * 0.24, by + box * 0.52,
                             bx + box * 0.44, by + box * 0.72,
                             bx + box * 0.78, by + box * 0.28,
                             fill="#ffffff", width=max(2, p(2)), capstyle="round",
                             joinstyle="round")

        # 图标
        size = p(44)
        icon_y = y + (h - size) / 2
        icon_x = bx + box + p(12)
        percent = getattr(item, "percent", None)
        # 金色边框：只有「已解锁 且 全球 < 10%」才有（Steam 的规则）
        glow = rarity_mod.is_rare(item.unlocked, percent)

        # 稀有成就：金晕先画（在图标**后面**），再把图标盖上去。
        # 光晕所有稀有行共用同一张图，整个界面只渲染一次；它是静态的，不转。
        if glow:
            spread = self.app.rare_spread
            halo = self.app.photos.glow((size + 2 * spread,) * 2, spread,
                                        rarity_mod.GOLD_GLOW, rarity_mod.GOLD_CORE)
            if halo is not None:
                self.create_image(icon_x - spread, icon_y - spread,
                                  image=halo, anchor="nw")

        photo = (self.app.photos.get(("a", item.icon_path), path=item.icon_path,
                                     size=(size, size), fit="contain",
                                     background=(20, 26, 34))
                 if item.icon_path
                 else self.app.photos.placeholder((size, size), background=(30, 38, 50)))
        self.create_image(icon_x, icon_y, image=photo, anchor="nw")

        # 状态（右侧，先算出来才能给标题留宽度）
        state_text = ("已解锁\n" + item.unlock_time_text) if unlocked and item.unlock_time_text \
            else ("已解锁" if unlocked else "未解锁")
        state_w = p(120)
        self.create_text(x1 - p(14), y + h / 2, text=state_text, anchor="e", fill=accent,
                         font=self.app.f_tiny, justify="right")

        # 稀有成就额外标一行解锁率（Steam 的 RareLabel 就是 #e4a74a）。
        # 拿到了用亮金，还没拿到用暗金 —— 这样「稀有成就」筛选出来的行不会看着像坏了。
        pct = rarity_mod.percent_text(percent)
        if pct and rarity_mod.is_rare_percent(percent):
            self.create_text(x1 - p(14), y + h - p(6),
                             text=f"★ {pct} 玩家拥有", anchor="se",
                             fill=rarity_mod.GOLD_TEXT if unlocked else rarity_mod.GOLD_DIM,
                             font=self.app.f_tiny, justify="right")

        # 标题 / 描述
        tx = icon_x + size + p(12)
        max_w = max(p(80), x1 - state_w - tx)
        title = item.title or item.api_name
        if item.hidden and not unlocked:
            title = "[隐藏] " + title
        desc = item.description or "—"
        if item.hidden and not unlocked and not item.description:
            desc = "隐藏成就，解锁后显示描述"
        self.create_text(tx, y + p(15), text=self._fit(self.app.f_row, title, max_w),
                         anchor="nw", fill=accent, font=self.app.f_row)
        self.create_text(tx, y + p(38), text=self._fit(self.app.f_tiny, desc, max_w),
                         anchor="nw", fill=C["muted"], font=self.app.f_tiny)

    # -- 交互 --------------------------------------------------------------

    def index_at(self, y) -> int:
        index = int((self.canvasy(y) - self.px(2)) // self.step())
        return index if 0 <= index < len(self.items) else -1

    def _on_motion(self, event):
        index = self.index_at(event.y)
        if index != self.hover:
            self.hover = index
            self.configure(cursor="hand2" if index >= 0 else "arrow")
            self.redraw()

    def _on_leave(self, _event=None):
        if self.hover != -1:
            self.hover = -1
            self.redraw()

    def _on_click(self, event):
        index = self.index_at(event.y)
        if index < 0:
            return
        item = self.items[index]
        item.selected = not item.selected
        self.redraw()
        if self.on_change:
            self.on_change()


# --------------------------------------------------------------------------
# 主窗口
# --------------------------------------------------------------------------


APP_USER_MODEL_ID = "SteamAchieveTool.AchievementTool"


def set_app_user_model_id() -> None:
    """给进程一个独立的 AppUserModelID —— **任务栏图标就是靠它归属的**。

    不改这个的话，Windows 会把窗口的任务栏按钮归到 ``pythonw.exe`` 名下，
    于是**任务栏显示的是 Python 的图标**，而标题栏已经是自己的图标了
    （``iconbitmap`` 只改窗口图标，管不到任务栏归属）。

    必须在**创建任何窗口之前**调用，否则任务栏按钮已经建好了再改是无效的。
    """
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (OSError, AttributeError):
        pass


class App(tk.Tk):
    def __init__(self, tool_root: str, resource_root: str = "", scale: float = 0.0):
        # 必须在 super().__init__()（建 Tk 根窗口）之前设置
        set_app_user_model_id()
        super().__init__()
        self.tool_root = os.path.abspath(tool_root)
        # 只读资源（图标等）：exe 里在 _MEIPASS，源码运行时就是 tool_root
        self.resource_root = os.path.abspath(resource_root) if resource_root else self.tool_root
        self.runtime_dir = os.path.join(self.tool_root, "runtime")
        self.icon_cache = os.path.join(self.tool_root, "iconcache")
        self.scale = scale if scale > 0 else (dpi.SCALE or 1.0)

        self.store = Store(self.tool_root)
        self.photos = gdiimage.PhotoCache(tk)

        self.steam_root: Optional[str] = None
        self.libraries: List[str] = []
        self.account = steam.SteamAccount()
        self.games: List[steam.SteamGame] = []
        self.httpcache: Optional[steam.HttpCache] = None
        self.client = steamapi.ProbeClient(self.tool_root, self.runtime_dir,
                                           icon_cache=self.icon_cache)

        self.current: Optional[steam.SteamGame] = None
        self.rows: List[steamapi.Achievement] = []
        self._rendered_appid: Optional[int] = None   # 当前列表画的是哪个游戏
        self.icons = icons_mod.IconStore(self.tool_root)
        self.rarity = rarity_mod.RarityStore(
            self.tool_root, proxy=str(self.store.get("proxy") or ""))
        self._rarity_pending: set = set()             # 正在取解锁率的 appid
        # 稀有成就金光：spread 是光晕往外扩多少像素（行高 66、图标 44，留 2px 余量）
        self.rare_spread = self.px(9)
        self._icon_pending: set = set()               # 正在下载的 (appid, 哈希)
        self._icon_redraw_job: Optional[str] = None
        self._api_lock = threading.Lock()
        self._busy = False
        self._cancelled = False
        self._suppress_select = False
        self._suppress_header = False
        self._auto_probe_job: Optional[str] = None
        self._pending_rows_games: List[steam.SteamGame] = []
        self._probe_queue: List[steam.SteamGame] = []
        self._probe_done = 0
        self._probe_total = 0
        self._probe_skipped = 0
        self._probe_tail = ""
        self._flush_job: Optional[str] = None
        self._search_job: Optional[str] = None
        self._account_job: Optional[str] = None
        self._account_sig: Optional[tuple] = None    # (steam 在跑?, ActiveUser)
        self._reprobe_after_scan = False             # 「重新扫描」要求真的重探一遍
        self._risk_pending: set = set()
        self._backfill: List[steam.SteamGame] = []   # 后台持续探测队列
        self._icon_path = ""
        self._save_dialog = None
        self.achievement_filter = ""      # "" / locked / unlocked

        self.title("Steam 一键成就工具")
        self.geometry(f"{self.px(1440)}x{self.px(900)}")
        self.minsize(self.px(1120), self.px(700))
        self.configure(bg=C["bg"])
        self._set_window_icon()
        self._fonts()
        self._apply_style()
        self._build_toolbar()
        self._build_body()
        self._build_statusbar()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(60, self.bootstrap)
        self._watch_account()

    # -- 缩放 --------------------------------------------------------------

    def px(self, value: float) -> int:
        """设计稿像素 → 当前 DPI 下的像素。"""
        return max(1, int(round(value * self.scale)))

    @property
    def dpi_text(self) -> str:
        return f"{int(round(self.scale * 96))} DPI / {self.scale * 100:.0f}%"

    def _set_window_icon(self):
        icon = os.path.join(self.resource_root, "assets", "icon.ico")
        if not os.path.isfile(icon):
            return
        try:
            self.iconbitmap(icon)
            self._icon_path = icon
        except tk.TclError:
            self._icon_path = ""

    def _fonts(self):
        """字号**跟随系统**：以系统 UI 字体的像素高度为基准，再做 DPI 缩放。

        这样用户把 Windows 缩放/字号调大，界面文字也会跟着变大，
        而不是固定死在某几个像素值上。
        """
        global SYSTEM_FAMILY
        SYSTEM_FAMILY = dpi.system_font_family()
        # system_ui_font_px 在 DPI 感知进程里读到的已经是**物理像素**，
        # 所以不需要再乘缩放；只有取不到时才用缩放后的兜底值。
        base = dpi.system_ui_font_px(fallback=self.px(12))
        self.base_font_px = max(11, min(48, int(base)))
        p = self.base_font_px
        self.f_title = pick_font(self, p + 7, bold=True)
        self.f_h2 = pick_font(self, p + 1, bold=True)
        self.f_body = pick_font(self, p)
        self.f_small = pick_font(self, p - 1)
        self.f_tiny = pick_font(self, p - 2)
        self.f_row = pick_font(self, p, bold=True)

    def _apply_style(self):
        p = self.px
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background=C["panel"], fieldbackground=C["panel"],
                        foreground=C["text"], rowheight=p(40), borderwidth=0, relief="flat",
                        bordercolor=C["panel"], lightcolor=C["panel"], darkcolor=C["panel"])
        # clam 的 Treeview 默认带一圈浅色外框，去掉 field/padding 层才能彻底消除
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.map("Treeview", background=[("selected", C["sel"])],
                  foreground=[("selected", "#ffffff")])
        style.configure("Treeview.Heading", background=C["panel2"], foreground=C["muted"],
                        relief="flat", font=self.f_small, padding=(p(6), p(5)),
                        borderwidth=0, bordercolor=C["panel2"],
                        lightcolor=C["panel2"], darkcolor=C["panel2"])
        style.map("Treeview.Heading", background=[("active", C["panel3"])])
        for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(name, gripcount=0, background=C["panel3"], darkcolor=C["panel3"],
                            lightcolor=C["panel3"], troughcolor=C["bg"], bordercolor=C["bg"],
                            arrowcolor=C["muted"], relief="flat", borderwidth=0,
                            arrowsize=p(14))
            style.map(name,
                      background=[("pressed", C["accent"]), ("active", C["sel"]),
                                  ("disabled", C["panel"])],
                      darkcolor=[("pressed", C["accent"]), ("active", C["sel"])],
                      lightcolor=[("pressed", C["accent"]), ("active", C["sel"])],
                      arrowcolor=[("active", C["text"])])
        style.configure("Slim.Horizontal.TProgressbar", background=C["accent"],
                        troughcolor=C["panel3"], borderwidth=0, thickness=p(6))
        style.configure("Mini.Horizontal.TProgressbar", background=C["ok"],
                        troughcolor=C["panel3"], borderwidth=0, thickness=p(8))
        style.configure("TCombobox", fieldbackground=C["panel2"], background=C["panel2"],
                        foreground=C["text"], arrowcolor=C["muted"], borderwidth=0,
                        padding=p(4))
        style.map("TCombobox", fieldbackground=[("readonly", C["panel2"])])
        self.option_add("*TCombobox*Listbox.background", C["panel2"])
        self.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        self.option_add("*TCombobox*Listbox.font", self.f_small)

    def _button(self, parent, text, command, kind="normal", width=None, font=None):
        """统一的圆角按钮。

        视觉与交互参考 **Element UI**：4px 级圆角、纯色主按钮、
        次级按钮「描边 + 悬停染色」、按下时颜色加深、禁用态灰化。
        原生 ``tk.Button`` 在 Windows 上永远是直角，所以这里自绘。
        """
        p = self.px
        palette = {
            # kind: (bg, fg, border, hover_bg, hover_fg, hover_border, active_bg)
            "normal": (EL["default_bg"], EL["default_text"], EL["default_border"],
                       EL["default_hover_bg"], EL["default_hover_text"],
                       EL["default_hover_border"], EL["default_hover_bg"]),
            "primary": (EL["primary"], "#ffffff", EL["primary"],
                        EL["primary_hover"], "#ffffff", EL["primary_hover"],
                        EL["primary_active"]),
            "outline": (EL["plain_primary_bg"], EL["primary"], EL["plain_primary_border"],
                        EL["plain_primary_hover_bg"], EL["primary_hover"], EL["primary"],
                        EL["plain_primary_hover_bg"]),
            "ok": (EL["plain_success_bg"], EL["success"], EL["plain_success_border"],
                   "#1b3a1f", EL["success_hover"], EL["success"], "#1b3a1f"),
            "danger": (EL["plain_danger_bg"], EL["danger"], EL["plain_danger_border"],
                       "#3a2226", EL["danger_hover"], EL["danger"],
                       EL["danger_active"]),
            "ghost": (C["bg"], C["muted"], "",
                      C["panel2"], EL["primary"], "", C["panel3"]),
        }[kind]
        try:
            container = parent.cget("bg")
        except tk.TclError:
            container = C["panel"]
        return widgets.RoundedButton(
            parent, text=text, command=command, bg=palette[0], fg=palette[1],
            hover_bg=palette[3], hover_fg=palette[4], hover_border=palette[5],
            active_bg=palette[6], active_fg=palette[4],
            disabled_bg=EL["disabled_bg"], disabled_fg=EL["disabled_text"],
            disabled_border=EL["disabled_border"],
            border=palette[2], radius=p(6), border_width=p(1),
            padx=p(15), pady=p(8), font=font or self.f_body,
            canvas_bg=container, width=width,
        )

    # -- 顶部工具条 --------------------------------------------------------

    def _build_toolbar(self):
        p = self.px
        bar = tk.Frame(self, bg=C["panel"], height=p(64))
        bar.pack(side="top", fill="x")
        bar.pack_propagate(False)

        left = tk.Frame(bar, bg=C["panel"])
        left.pack(side="left", padx=p(14), pady=p(12))
        # reprobe=True：用户点这个按钮就是要「真的重扫」，不能拿缓存糊弄
        self._button(left, "重新扫描", lambda: self.scan_games(reprobe=True), "primary",
                     font=self.f_small).pack(side="left")
        self._button(left, "手动添加游戏", self.open_manual_dialog,
                     font=self.f_small).pack(side="left", padx=p(6))
        self._button(left, "全部探测成就", self.probe_all,
                     font=self.f_small).pack(side="left", padx=p(6))
        self._button(left, "风险说明", self.show_risk_help, "ghost",
                     font=self.f_small).pack(side="left", padx=p(6))

        right = tk.Frame(bar, bg=C["panel"])
        right.pack(side="right", padx=p(14), pady=p(12))
        self.lbl_account = tk.Label(right, text="账号: —", bg=C["panel"], fg=C["text"],
                                    font=self.f_small)
        self.lbl_account.pack(side="right", padx=(p(12), 0))
        self.lbl_steam = tk.Label(right, text="Steam: 检测中…", bg=C["panel"], fg=C["muted"],
                                  font=self.f_small)
        self.lbl_steam.pack(side="right", padx=(0, p(16)))

        tk.Frame(self, bg=C["border_soft"], height=1).pack(side="top", fill="x")

    # -- 主体 --------------------------------------------------------------

    def _build_body(self):
        p = self.px
        pane = tk.PanedWindow(self, orient="horizontal", bg=C["bg"], sashwidth=p(6),
                              sashrelief="flat", bd=0)
        pane.pack(side="top", fill="both", expand=True)

        left = tk.Frame(pane, bg=C["panel"])
        pane.add(left, minsize=p(440), width=p(500))

        head = tk.Frame(left, bg=C["panel"])
        head.pack(fill="x", padx=p(14), pady=(p(14), p(8)))
        tk.Label(head, text="已安装游戏", bg=C["panel"], fg=C["text"],
                 font=self.f_h2).pack(side="left")
        self.lbl_count = tk.Label(head, text="0 个", bg=C["panel"], fg=C["muted"],
                                  font=self.f_small)
        self.lbl_count.pack(side="right")

        search = tk.Frame(left, bg=C["panel"])
        search.pack(fill="x", padx=p(14), pady=(0, p(10)))
        self.var_filter = tk.StringVar()
        self.var_filter.trace_add("write", lambda *_: self._schedule_tree_refresh())
        entry = tk.Entry(search, textvariable=self.var_filter, bg=C["panel2"], fg=C["text"],
                         insertbackground=C["text"], relief="flat", highlightthickness=1,
                         highlightbackground=C["border"], highlightcolor=C["accent"],
                         font=self.f_small)
        entry.pack(side="left", fill="x", expand=True, ipady=p(5))
        self.var_hide_tools = tk.BooleanVar(value=True)
        tk.Checkbutton(search, text="隐藏工具", variable=self.var_hide_tools,
                       command=self.refresh_tree, bg=C["panel"], fg=C["muted"],
                       selectcolor=C["panel2"], activebackground=C["panel"],
                       activeforeground=C["text"], bd=0, font=self.f_small).pack(
            side="left", padx=(p(10), 0))

        holder = tk.Frame(left, bg=C["panel"])
        holder.pack(fill="both", expand=True, padx=(p(14), p(6)), pady=(0, p(14)))

        self.tree = ttk.Treeview(holder, columns=("ach", "perfect", "risk"),
                                 show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="游戏", anchor="w")
        self.tree.heading("ach", text="成就", anchor="center")
        self.tree.heading("perfect", text="完美", anchor="center")
        self.tree.heading("risk", text="风险", anchor="center")
        self.tree.column("#0", width=p(250), minwidth=p(170), anchor="w", stretch=True)
        self.tree.column("ach", width=p(80), minwidth=p(68), anchor="center", stretch=False)
        self.tree.column("perfect", width=p(58), minwidth=p(52), anchor="center", stretch=False)
        self.tree.column("risk", width=p(70), minwidth=p(60), anchor="center", stretch=False)
        self.tree.tag_configure("perfect", foreground=C["ok"])
        self.tree.tag_configure("none", foreground=C["muted"])
        self.tree.tag_configure("tool", foreground=C["dim"])
        self.tree.tag_configure("risk_extreme", foreground="#ff8a8a")
        self.tree.tag_configure("risk_high", foreground="#ffab6b")
        self.tree.tag_configure("risk_medium", foreground=C["warn"])

        vsb = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree_vsb = vsb
        self.tree.bind("<<TreeviewSelect>>", self._on_select_game)
        self.tree.bind("<Double-1>", lambda _e: self.probe_current(force=True))
        self.tree.bind("<Button-3>", self._on_game_menu)
        self.tree.bind("<Button-2>", self._on_game_menu)   # 少数鼠标/触控板的中键位
        self.tree.bind("<Configure>", lambda _e: self._sync_game_scroll(), add="+")

        right = tk.Frame(pane, bg=C["bg"])
        pane.add(right, minsize=p(640))
        self._build_detail(right)

    def _build_detail(self, parent):
        p = self.px

        # ---- 游戏头卡 ----
        header = tk.Frame(parent, bg=C["panel"])
        header.pack(fill="x", padx=p(14), pady=(p(14), 0))

        icon_box = tk.Frame(header, bg=C["panel2"], width=p(92), height=p(92))
        icon_box.pack(side="left", padx=(p(10), p(14)), pady=p(12))
        icon_box.pack_propagate(False)
        self.lbl_icon = tk.Label(icon_box, bg=C["panel2"])
        self.lbl_icon.pack(expand=True)

        info = tk.Frame(header, bg=C["panel"])
        info.pack(side="left", fill="x", expand=True, pady=p(12))
        # 标题这一行：名字在左，云存档徽章紧跟在名字后面（上下结构不变）
        title_row = tk.Frame(info, bg=C["panel"])
        title_row.pack(fill="x")
        self.lbl_title = tk.Label(title_row, text="请选择左侧的游戏", bg=C["panel"],
                                  fg=C["text"], font=self.f_title, anchor="w")
        self.lbl_title.pack(side="left")
        # 云存档徽章：绿圈「云」=支持，红圈「云」=不支持（鼠标悬浮看说明）
        self.cloud_badge = tk.Canvas(title_row, width=p(22), height=p(22), bg=C["panel"],
                                     highlightthickness=0, bd=0, cursor="hand2")
        self.cloud_badge.pack(side="left", padx=(p(8), 0))
        HoverTip(self.cloud_badge, lambda: getattr(self, "_cloud_tip", "Steam 云存档：未知"))
        self._cloud_tip = "Steam 云存档：未知"
        self._cloud_cache: Dict[int, bool] = {}
        self.lbl_sub = tk.Label(info, text="", bg=C["panel"], fg=C["muted"],
                                font=self.f_small, anchor="w", justify="left")
        self.lbl_sub.pack(fill="x", pady=(p(4), p(8)))

        prog_row = tk.Frame(info, bg=C["panel"])
        prog_row.pack(fill="x")
        # 自绘的圆角进度条：ttk 的那条在 Windows 上自带一圈描边和高光，去不干净，
        # 圆角也做不出来
        self.prog_game = widgets.ProgressBar(
            prog_row, track="#1d2733", fill="#4ade80", fill_light="#4ade80",
            bg=C["panel"], height=p(10), radius=p(5), show_text=False,
            width=p(240))
        self.prog_game.pack(side="left", fill="x", expand=True)
        self.lbl_prog = tk.Label(prog_row, text="", bg=C["panel"], fg=C["muted"],
                                 font=self.f_small, width=22, anchor="w")
        self.lbl_prog.pack(side="left", padx=(p(10), 0))

        self.lbl_risk = tk.Label(header, text="", bg=C["panel"], fg=C["muted"],
                                 font=self.f_h2, padx=p(14), pady=p(6))
        self.lbl_risk.pack(side="right", padx=p(12))

        # 风险结论（不再挂悬浮提示）
        self.lbl_verdict = tk.Label(parent, text="", bg=C["panel2"], fg=C["text"],
                                    font=self.f_small, anchor="w", justify="left",
                                    wraplength=p(900), padx=p(14), pady=p(10))
        self.lbl_verdict.pack(fill="x", padx=p(14), pady=(p(10), 0))

        # ---- 操作栏（显眼）----
        action_wrap = tk.Frame(parent, bg=C["panel2"])
        action_wrap.pack(fill="x", padx=p(14), pady=(p(10), p(8)))
        actions = tk.Frame(action_wrap, bg=C["panel2"])
        actions.pack(fill="x", padx=p(10), pady=p(8))

        self.btn_saves = self._button(actions, "存档管理", self.open_save_manager,
                                      "outline", font=self.f_h2)
        self.btn_saves.pack(side="left")
        self.btn_reprobe = self._button(actions, "重新探测", lambda: self.probe_current(force=True),
                                        "outline", font=self.f_h2)
        self.btn_reprobe.pack(side="left", padx=p(8))
        tk.Frame(actions, bg=C["border"], width=1).pack(side="left", fill="y",
                                                        padx=p(10), pady=p(2))

        # 「选择成就」= 筛选器（只筛显示，不自动勾选）。包一层 Frame 来画边框：
        # tk.Menubutton 在 Windows 上自带的浅色边框用 highlightthickness=0 也去不干净。
        self.btn_select = widgets.RoundedButton(
            actions, text="成就筛选：全部  ▾", bg=C["panel3"], fg=C["text"],
            hover_bg=C["sel"], border=C["border"], radius=p(6), border_width=p(1),
            padx=p(15), pady=p(8), font=self.f_body, canvas_bg=C["panel2"],
            command=self.open_filter_menu)
        self.btn_select.pack(side="left")

        self.btn_unlock = self._button(actions, "一键解锁选中", self.do_unlock, "primary",
                                       font=self.f_small)
        self.btn_unlock.pack(side="right")
        self.btn_rollback = self._button(actions, "回退选中", self.do_rollback, "danger",
                                         font=self.f_small)
        self.btn_rollback.pack(side="right", padx=p(8))
        self.lbl_sel = tk.Label(actions, text="已选 0", bg=C["panel2"], fg=C["muted"],
                                font=self.f_small)
        self.lbl_sel.pack(side="right", padx=p(12))

        # 兼容旧测试里的属性
        self.var_only_selected = tk.BooleanVar(value=False)
        self.var_only_locked = tk.BooleanVar(value=False)

        # ---- 成就表 ----
        table = tk.Frame(parent, bg=C["bg"])
        table.pack(fill="both", expand=True, padx=p(14), pady=(0, p(14)))

        bar = tk.Frame(table, bg=C["panel2"])
        bar.pack(fill="x")
        self.var_select_all = tk.BooleanVar(value=False)
        self.box_all = CheckBox(bar, self.var_select_all, command=self._on_header_check,
                                size=p(20), bg=C["panel2"], fill_off=C["panel2"],
                                fill_hover=C["panel3"])
        self.box_all.pack(side="left", padx=(p(14), p(10)), pady=p(8))
        self.lbl_all = tk.Label(bar, text="全选 / 全不选", bg=C["panel2"], fg=C["muted"],
                                font=self.f_small, cursor="hand2")
        self.lbl_all.pack(side="left")
        self.lbl_all.bind("<Button-1>", lambda _e: self.box_all._on_click())
        self.lbl_table = tk.Label(bar, text="", bg=C["panel2"], fg=C["muted"],
                                  font=self.f_small)
        self.lbl_table.pack(side="right", padx=p(14))

        body = tk.Frame(table, bg=C["bg"])
        body.pack(fill="both", expand=True, pady=(p(4), 0))

        self.canvas = AchievementList(body, self, on_change=self._on_row_change)
        vsb = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vsb.set)
        self.canvas.vsb = vsb
        self.canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    def _mk_check(self, parent, text, variable, command):
        holder = tk.Frame(parent, bg=C["panel2"])
        box = tk.Frame(holder, bg=C["panel2"])
        box.pack(side="left")
        tk.Label(holder, text=text, bg=C["panel2"], fg=C["muted"], font=self.f_small).pack(
            side="left", padx=(self.px(2), 0))
        checkbox = CheckBox(box, variable, command=command, size=self.px(18),
                            bg=C["panel2"], fill_off=C["panel2"], fill_hover=C["panel3"])
        checkbox.pack()
        holder.checkbox = checkbox  # type: ignore[attr-defined]
        holder.bind("<Button-1>", lambda _e: checkbox._on_click())
        return holder

    def _build_statusbar(self):
        p = self.px
        bar = tk.Frame(self, bg=C["panel"], height=p(42))
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        tk.Frame(bar, bg=C["border_soft"], height=1).pack(side="top", fill="x")
        self.lbl_status = tk.Label(bar, text="就绪", bg=C["panel"], fg=C["text"],
                                   font=self.f_small, anchor="w")
        self.lbl_status.pack(side="left", padx=p(14))
        # dll / DPI 这行做成一个小标签块：灰字直接压在深色底上会发虚看不清
        self.lbl_dll = tk.Label(bar, text="", bg=C["panel2"], fg="#cfd9e6",
                                font=self.f_small, cursor="hand2",
                                padx=p(10), pady=p(3))
        self.lbl_dll.pack(side="right", padx=p(12))
        self.lbl_dll.bind("<Button-1>", lambda _e: self.pick_dll())
        HoverTip(self.lbl_dll, lambda: "点击可手动指定 steam_api64.dll\n"
                                       "Steam 客户端不自带该文件，它随游戏分发")
        # 进度条：细胶囊 + 纯蓝填充；条子里不放文字，
        # 百分比跟在小标签里显示在条子右边；长度铺满状态栏中间的空档（和你画的红框一样长）
        self.lbl_percent = tk.Label(bar, text="", bg=C["panel"], fg="#c3cede",
                                    font=self.f_small, anchor="w", width=6)
        self.progress = widgets.ProgressBar(
            bar, track="#202934", fill=EL["primary"], fill_light=EL["primary"],
            bg=C["panel"], height=p(14), radius=p(7), font=self.f_tiny, show_text=False,
            width=p(200))
        self._progress_visible = False
        self._progress_token = 0
        self._offline_warned = False     # 一个会话只提醒一次「没有网络」

    def _on_wheel(self, event):
        try:
            self.canvas.yview_scroll(int(-event.delta / 120), "units")
        except tk.TclError:
            pass

    # -- 小工具 ------------------------------------------------------------

    def log(self, message: str):
        self.set_status(message)

    def set_status(self, message: str):
        try:
            self.after(0, lambda: self.lbl_status.configure(text=message))
        except (RuntimeError, tk.TclError):
            pass

    def _toggle_progress(self, visible: bool):
        """干活时才显示进度条 + 百分比，空闲时整块收起来。

        刻意**不用状态标记做提前返回**：一旦标记和实际 pack 状态不同步，
        就会出现「该显示却一直不显示」。pack / pack_forget 本身很便宜。
        """
        p = self.px
        try:
            if visible:
                # 先 pack 百分比（它最靠右），再让条子吃掉中间剩下的宽度
                self.lbl_percent.pack(side="right", padx=(p(6), p(10)))
                self.progress.pack(side="right", padx=(p(4), 0), pady=p(9),
                                   fill="x", expand=True)
            else:
                self.progress.pack_forget()
                self.lbl_percent.pack_forget()
                self.lbl_percent.configure(text="")
                self.progress.set(0)
        except tk.TclError:
            pass

    def set_progress(self, value: float, text: Optional[str] = None):
        self._progress_token += 1
        value = float(value)
        show = value > 0
        try:
            self.after(0, lambda: self._toggle_progress(show))
            self.after(0, lambda: self.progress.set(value))
            if show:
                self.after(0, lambda: self.lbl_percent.configure(text=f"{value:.0f}%"))
        except (RuntimeError, tk.TclError):
            pass

    def clear_progress_later(self, delay: int = 1600):
        """过一会儿把进度条收起来 —— 但如果期间又有新任务开始，就别收。"""
        token = self._progress_token

        def maybe_hide():
            if self._progress_token == token:
                self.set_progress(0)

        try:
            self.after(delay, maybe_hide)
        except (RuntimeError, tk.TclError):
            pass

    def pulse_progress(self, text: str = ""):
        """长度未知的等待用不确定态动画；这时百分比没意义，改成显示在做什么。"""
        try:
            self.after(0, lambda: self._toggle_progress(True))
            self.after(0, lambda t=text: self.lbl_percent.configure(text=self._short(t)))
            self.after(0, lambda t=text: self.progress.start_pulse(t))
        except (RuntimeError, tk.TclError):
            pass

    @staticmethod
    def _short(text: str, limit: int = 8) -> str:
        text = (text or "").strip()
        return text if len(text) <= limit else text[:limit - 1] + "…"

    def stop_pulse(self):
        try:
            self.after(0, self.progress.stop_pulse)
        except (RuntimeError, tk.TclError):
            pass

    def _run_async(self, work: Callable, on_done: Optional[Callable] = None,
                   on_error: Optional[Callable] = None, busy: bool = True,
                   silent: bool = False, on_start: Optional[Callable] = None):
        """把 ``work`` 丢到后台线程跑。

        ⚠️ **任何「清空现有数据」的动作都必须放进 ``on_start``，不能写在调用
        ``_run_async`` 之前。** 因为忙的时候这里会直接拒绝并返回 False ——
        要是调用方已经先把列表清空了，就会出现「数据没了、任务也没跑起来」的
        永久空白（用户报的 bug：全部探测成就没结束时点「重新扫描」，列表全空）。
        ``on_start`` 只在**确认能开始**（已占住 _busy）之后调用一次。
        """
        if busy and self._busy:
            if not silent:
                messagebox.showinfo("请稍候", "当前还有任务在执行，请等待完成。")
            return False
        self._busy = busy
        # 只有真正要开始跑的任务才有资格清掉「取消」标记；
        # 被拒绝的调用不该把正在跑的那个任务的取消请求抹掉。
        self._cancelled = False
        if on_start is not None:
            try:
                on_start()
            except Exception:
                self._busy = False
                raise

        def worker():
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                err = exc
                self._busy = False
                try:
                    self.after(0, lambda: self._handle_error(err, on_error))
                except (RuntimeError, tk.TclError):
                    pass
            else:
                self._busy = False
                if on_done:
                    try:
                        self.after(0, lambda: on_done(result))
                    except (RuntimeError, tk.TclError):
                        pass
        threading.Thread(target=worker, daemon=True).start()
        return True

    def run_detached(self, work: Callable, on_done: Optional[Callable] = None,
                     on_error: Optional[Callable] = None, quiet: bool = False):
        """跑一个和游戏列表无关的后台任务（存档管理、校验等）。

        这类任务不抢 :attr:`_busy`：``_busy`` 是给「扫描游戏库 / 解锁成就」
        这种会动主列表的操作准备的。以前共用同一个锁，导致扫描还没结束时
        打开存档管理点任何按钮都会被静默丢掉，界面一直停在「正在扫描…」。
        """

        def worker():
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                def report(err=exc):
                    if on_error:
                        on_error(err)
                    elif not quiet:
                        self.set_status(f"出错：{err}")
                        messagebox.showerror("出错了", str(err))
                try:
                    self.after(0, report)
                except (RuntimeError, tk.TclError):
                    pass
            else:
                if on_done:
                    try:
                        self.after(0, lambda: on_done(result))
                    except (RuntimeError, tk.TclError):
                        pass

        threading.Thread(target=worker, daemon=True).start()

    def _handle_error(self, exc: Exception, on_error: Optional[Callable]):
        self.set_progress(0)
        if on_error:
            on_error(exc)
        else:
            self.set_status(f"出错：{exc}")
            messagebox.showerror("出错了", str(exc))

    def _schedule_tree_refresh(self):
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except (tk.TclError, ValueError):
                pass
        self._search_job = self.after(180, self._do_tree_refresh)

    def _do_tree_refresh(self):
        self._search_job = None
        self.refresh_tree()

    # -- 启动流程 ----------------------------------------------------------

    def bootstrap(self):
        self.set_status("正在定位 Steam…")
        preferred = self.store.get("steam_root")
        self.steam_root = steam.find_steam_root(preferred)
        if not self.steam_root:
            self.set_status("未找到 Steam 安装目录")
            self.lbl_steam.configure(text="Steam: 未找到")
            if messagebox.askyesno("未找到 Steam",
                                   "没有自动定位到 Steam 安装目录。\n\n要现在手动选择 Steam 目录吗？"):
                self.pick_steam_root()
            return

        self.store.set("steam_root", self.steam_root)
        self.store.save_config()
        self.libraries = steam.library_folders(self.steam_root)
        self.httpcache = steam.HttpCache(self.steam_root)
        self.icons.attach_steam_root(self.steam_root)
        self.account = steam.current_account(self.steam_root)
        self.client.configure(steam_root=self.steam_root, language=ACHIEVEMENT_LANGUAGE)

        self.lbl_steam.configure(text=f"Steam: {self.steam_root}")
        self._sync_account_label()

        self._prepare_api()
        self._ensure_steam_running("扫描游戏库")
        self.scan_games()

    def _sync_account_label(self, reload_account: bool = False):
        """刷新账号显示。

        ⚠ 只有 ``signed_in`` 才显示名字和 ID。``loginusers.vdf`` 是「登录过谁」的
        历史记录，Steam 关着 / 停在登录界面时它照样有内容 —— 以前直接显示它，
        于是「没登录也显示我的名字」（用户报的 bug）。
        """
        if reload_account and self.steam_root:
            self.account = steam.current_account(self.steam_root)
        if self.account.signed_in:
            text = f"账号: {self.account.display}  ·  ID {self.account.steamid64 or '未知'}"
        else:
            text = f"账号: {self.account.display}"
        self.lbl_account.configure(text=text)
        self.title(f"Steam 一键成就工具 — {self.account.persona_name}"
                   if self.account.signed_in else "Steam 一键成就工具")

    def _watch_account(self):
        """盯着登录状态：Steam 开了/关了、换号了，标签要自己跟着变。

        以前只在**启动 / 重新扫描 / 换 Steam 目录**这三处重读账号，所以
        「开着工具，然后把 Steam 关掉」时标签会一直挂着旧名字 —— 用户就是这么
        发现「没登录也显示我的名字」的。

        每 3 秒比一次状态签名 ``(Steam 在跑?, ActiveUser)``；签名没变就什么都不做
        （两次系统调用，很便宜）；变了才去解析 ``loginusers.vdf`` 并刷新标签。
        """
        try:
            sig = (steam.is_steam_running(), steam.active_user_id())
            if sig != self._account_sig:
                self._account_sig = sig
                if self.steam_root:
                    self._sync_account_label(reload_account=True)
        except Exception:  # noqa: BLE001 看门狗绝不能把自己搞崩
            pass
        try:
            self._account_job = self.after(3000, self._watch_account)
        except (tk.TclError, RuntimeError):
            self._account_job = None

    def _ensure_steam_running(self, reason: str = "") -> bool:
        """Steam 没启动就先提示用户启动它，再继续。

        成就的读取和写入都必须通过 Steam 客户端；没启动时探测只会拿到空数据，
        与其让用户对着一堆「未探测」发愣，不如直接说清楚。
        返回 False 表示用户点了「取消」（先不启动 Steam）。
        """
        if steam.is_steam_running():
            return True
        while True:
            again = messagebox.askretrycancel(
                "Steam 没有启动",
                "没有检测到 Steam 客户端正在运行"
                + (f"，无法{reason}。" if reason else "。") + "\n\n"
                "成就必须通过 Steam 读写，请先启动 Steam 客户端并登录，\n"
                "然后点「重试」继续。\n\n"
                "点「取消」则只显示游戏列表，成就相关功能暂不可用。")
            if not again:
                self.set_status("Steam 未运行：只显示游戏列表，成就功能暂不可用")
                return False
            if steam.is_steam_running():
                self.set_status("已检测到 Steam，继续…")
                return True

    def _effective_language(self) -> str:
        """成就文本固定用中文（语言选择功能已去掉）。"""
        return ACHIEVEMENT_LANGUAGE

    def _name_language(self) -> str:
        """游戏名**跟随 Steam 客户端自己的语言**：按区域显示什么就是什么。

        成就文本固定简体中文，但游戏名不该强行翻成中文 —— 客户端是英文界面的用户
        看到中文名反而陌生。取不到客户端语言就退回简体中文。
        """
        try:
            return steam.steam_ui_language() or ACHIEVEMENT_LANGUAGE
        except Exception:  # noqa: BLE001
            return ACHIEVEMENT_LANGUAGE

    def _name_prefer(self) -> tuple:
        """appinfo 取名时的语言优先顺序：客户端语言 → 简中 → 繁中 → 英文。"""
        ui = self._name_language()
        chain = [ui, "schinese", "sc_schinese", "tchinese", "english"]
        seen, out = set(), []
        for item in chain:
            if item and item not in seen:
                seen.add(item)
                out.append(item)
        return tuple(out)

    def _prepare_api(self, silent: bool = False) -> bool:
        """自动挑一个可用的 steam_api64.dll —— 用户不需要手动填任何东西。

        搜索顺序：上次用过的 → 自己 ``runtime/`` 里留的那份 → 所有游戏目录里的
        （含 Steamworks 公共运行库）。找到就**复制一份到 ``runtime/``**，
        以后哪怕游戏卸载了也照常能用。

        只做静态校验（解析 PE 导出），**不加载** DLL：加载会锁住文件，
        导致 worker 子进程无法读取。真正的 Steam 调用全部在子进程里做。

        找不到时**不弹窗打断**（打开即用优先）：状态栏给一行提示 + 可点击手动指定，
        等真的去探测/解锁成就时再提示。
        """
        cached = self.store.get("steam_api_dll")
        candidates: List[str] = []
        if cached and os.path.isfile(cached):
            candidates.append(cached)
        candidates.extend(steam.find_steam_api_dll(self.libraries,
                                                   extra_dirs=[self.runtime_dir]))
        rejected: List[str] = []
        for path in candidates:
            ok, detail = steamapi.validate_dll(path)
            if not ok:
                rejected.append(f"{os.path.basename(os.path.dirname(path))}: {detail}")
                continue
            keep = self._keep_dll(path)
            self.client.set_dll(keep or path)
            self.store.set("steam_api_dll", keep or path)
            self.store.save_config()
            self.lbl_dll.configure(text=f"steam_api64.dll {self.client.dll_version} "
                                        f"· {self.dpi_text}")
            if keep and keep != path:
                self.log(f"已把 steam_api64.dll 复制到 runtime/（{os.path.basename(os.path.dirname(path))}）")
            return True

        self.lbl_dll.configure(text="steam_api64.dll 缺失（点这里指定）")
        detail = "；".join(rejected[:2]) if rejected else "没有在任何游戏目录里找到"
        self.log(f"未找到可用 steam_api64.dll（{detail}）：游戏列表/存档/价格照常可用")
        if not silent:
            self.set_status("成就功能暂不可用：没找到 steam_api64.dll"
                            "（点右下角可指定；其余功能正常）")
        return False

    def _keep_dll(self, path: str) -> str:
        """把找到的 dll 复制到 ``runtime/``，做成「一次找到、长期可用」。"""
        target = os.path.join(self.runtime_dir, "steam_api64.dll")
        try:
            if os.path.abspath(path) == os.path.abspath(target):
                return target
            os.makedirs(self.runtime_dir, exist_ok=True)
            if not os.path.isfile(target) or os.path.getsize(target) != os.path.getsize(path):
                shutil.copy2(path, target)
            return target if os.path.isfile(target) else ""
        except OSError:
            return ""

    # -- 扫描 --------------------------------------------------------------

    def scan_games(self, force_risk: bool = False, reprobe: bool = False):
        """扫描游戏库。

        ``reprobe=True``（用户点「重新扫描」）表示**真的重扫**：缓存只用来把界面
        先填满，随后逐个游戏重新探测一遍成就，不再沿用探测缓存。
        启动时（``reprobe=False``）走的是老的省事路径：缓存先出内容，
        只补那些**还没探过**的游戏。

        顺序上做了两件事：
        1. **先按「游玩时长」排扫描顺序**：常玩的先补齐信息，不常玩的排后面；
        2. **命中缓存的先出内容**：已经有探测缓存的游戏排最前，插进去就是完整信息，
           剩下的边扫边补，全部加载完之后再在后台**持续探测**没探测过的游戏。

        游戏很多时要能边扫边看，所以整体拆成四段：
        1. **流式枚举**：扫到一个 appmanifest 就立刻插到列表里（不等全部扫完）
        2. 补齐图标 / 缓存里的成就与风险（风险**不在这里扫盘**，避免几百个游戏卡死）
        3. 后台取本地化名，取到一个刷新一行
        4. 最后全部完成后才做整体排序，并启动后台持续探测
        """
        if not self.steam_root:
            messagebox.showwarning("提示", "请先指定 Steam 目录。")
            return

        def work():
            games: List[steam.SteamGame] = []
            known = set()
            for game in steam.iter_installed_games(self.libraries, include_tools=True):
                if game.appid in known:
                    continue
                known.add(game.appid)
                games.append(game)
            for appid in self.store.manual_appids:
                if appid in known:
                    continue
                name = steam.app_name_from_registry(appid) or f"App {appid}"
                known.add(appid)
                games.append(steam.SteamGame(appid=appid, name=name, source="manual"))

            # 游玩时长决定扫描优先级（读 localconfig.vdf，很快）
            try:
                table = steam.playtime_by_appid(self.steam_root, self.account.account_id)
                steam.apply_playtime(games, table)
            except Exception:  # noqa: BLE001 排序退化而已，不能挡住扫描
                pass

            games = order_for_scan(games, self.store)
            total = len(games)
            self.set_status(f"已发现 {total} 个条目，正在补齐信息…")
            for game in games:
                self._post(lambda g=game: self._add_game_row(g))

            for index, game in enumerate(games, 1):
                short = game.display_name or game.name
                if len(short) > 14:
                    short = short[:13] + "…"
                self.set_progress(index / max(1, total) * 100,
                                  f"{index}/{total} · {short}")
                game.assets = steam.game_assets(self.steam_root, game.appid)
                cached = None if force_risk else self.store.get_risk(game.appid)
                # 风险检测要扫安装目录，几百个游戏会非常慢 —— 这里只用缓存，
                # 没缓存就留空，等用户点开该游戏时再在后台补
                game.risk = (risk.RiskReport.from_dict(game.appid, cached)
                             if cached else None)
                probe = self.store.get_probe(game.appid, ACHIEVEMENT_LANGUAGE)
                if probe:
                    self._apply_cache(game, probe)
                self._post(lambda g=game: self._update_game_row(g))
                if self._cancelled:
                    break
            self.store.save_cache()

            # 名称在扫描阶段只做「本地 + 缓存」，一次网络请求都不发：
            # 联网取名字慢（超时 5 秒）而且是并行的后台活儿，不能挡着列表出来
            self.set_status("正在匹配本地中文名…")
            self._resolve_names(games, live=True, network=False)
            return games

        def prepare():
            """确认能开始之后，才清空现有列表。

            ⚠️ 这几行以前写在 `_run_async` **前面**：正在「全部探测成就」时点
            「重新扫描」，`_run_async` 会因为忙直接拒绝，可列表和整棵树已经被
            清空了 —— 扫描没跑起来、也没人再往里填东西，界面就永久空白，
            必须再点一次「重新扫描」才能恢复。
            """
            # 顺手重新读一次账号状态：用户可能是在这期间才启动 Steam / 登录的
            self._sync_account_label(reload_account=True)
            self._reprobe_after_scan = bool(reprobe)
            self.games = []
            self.tree.delete(*self.tree.get_children())
            self.set_status("正在扫描游戏库…")
            self.pulse_progress("扫描游戏库")
            self.lbl_count.configure(text="0 个")

        self._run_async(work, self._on_games_scanned, on_start=prepare)

    def _post(self, fn: Callable):
        """从 worker 线程把操作丢回主线程。"""
        try:
            self.after(0, fn)
        except (RuntimeError, tk.TclError):
            pass

    def _add_game_row(self, game: steam.SteamGame):
        """扫描过程中每扫到一个就先记下来，**分批**刷到界面。

        ⚠️ 不能每个游戏都插一行再 `update_idletasks()`：1000 个游戏实测要 17 秒，
        等于每插一行就重排整个 Treeview；改成攒一小批（约 120ms）一次性插入，
        一次布局搞定，界面全程可点。
        """
        if any(g.appid == game.appid for g in self.games):
            return
        self.games.append(game)
        self._pending_rows_games.append(game)
        self.lbl_count.configure(text=f"{len(self.games)} 个")
        if self._flush_job is None:
            self._flush_job = self.after(120, self._flush_game_rows)

    def _flush_game_rows(self):
        """把攒下来的行一次性插进树里。

        ⚠️ 必须**幂等**：`refresh_tree()` 会整棵重建（它内部也插一遍所有游戏），
        而这个 flush 是 120 ms 防抖的，完全可能在 `refresh_tree()` 之后才触发 ——
        那时 `iid` 已经存在，再插一次就是
        ``TclError: Item <appid> already exists``，而且异常会打断整个循环。
        """
        self._flush_job = None
        pending, self._pending_rows_games = self._pending_rows_games, []
        inserted = 0
        for game in pending:
            if self.var_hide_tools.get() and game.is_tool:
                continue
            if self.tree.exists(str(game.appid)):
                continue                      # refresh_tree 已经插过了
            self._insert_game(game)
            inserted += 1
        if inserted:
            self.tree.update_idletasks()

    def _update_game_row(self, game: steam.SteamGame):
        iid = str(game.appid)
        if not self.tree.exists(iid):
            return
        label, photo, values, tags = self._game_row(game)
        try:
            self.tree.item(iid, text=label, image=photo, values=values, tags=tuple(tags))
        except tk.TclError:
            pass

    def _resolve_names(self, games: List[steam.SteamGame], live: bool = False,
                       network: bool = True) -> int:
        """把游戏名换成 Steam 的本地化名（中文）。

        优先级：商店接口缓存 → 联网取 → 本地 appinfo.vdf → 保持英文名。

        ``network=False`` 时**只做本地和缓存**（appinfo + namecache），一次网络请求都不发：
        扫描阶段用这个，保证列表秒出；拿不到的名字等工作线程在后台补。
        """
        if not self.steam_root:
            return 0
        language = self._effective_language()
        resolver = self._resolver()
        targets = [g for g in games if not g.is_tool]

        # 1) 本地 appinfo.vdf 兜底（离线，1.4MB 解析约 0.04 秒）
        offline: Dict[str, str] = {}
        try:
            offline = appinfo_mod.load_localized_names(self.steam_root, prefer=self._name_prefer())
        except Exception:
            offline = {}

        resolved = 0
        for game in targets:
            name = appinfo_mod.lookup(offline, game.name, game.installdir)
            if name:
                game.localized_name = name
                resolved += 1
                if live:
                    self._post(lambda g=game: self._update_game_row(g))

        # 2) 上网前先看缓存：命中就直接用，命不中且允许联网才发请求
        allow_network = bool(self.store.get("use_store_names", True)) and network
        pending = [g for g in targets if not g.localized_name]
        for game in pending:
            hit = resolver.cached(game.appid, language)
            if hit:
                game.localized_name = hit
                resolved += 1
                if live:
                    self._post(lambda g=game: self._update_game_row(g))

        if not allow_network:
            return resolved

        todo = [g for g in pending if not g.localized_name]
        if not todo:
            return resolved

        def progress(index: int, count: int, _appid: int):
            self.set_status(f"正在获取游戏名称 {index}/{count}…")

        got = resolver.resolve_many([g.appid for g in todo], language,
                                    allow_network=True, progress=progress)
        by_appid = {g.appid: g for g in todo}
        for appid, name in got.items():
            game = by_appid.get(appid)
            if game is None:
                continue
            game.localized_name = name
            resolved += 1
            if live:
                self._post(lambda g=game: self._update_game_row(g))

        # Steam 商店接口在国内常常要挂加速才通：还没名字的用小黑盒兜底
        still = [g for g in todo if not g.localized_name]
        if still:
            try:
                details = heybox_mod.fetch_many(
                    [g.appid for g in still],
                    proxy=str(self.store.get("proxy") or ""))
            except Exception:  # noqa: BLE001 兜底失败就算了
                details = {}
            for game in still:
                name = str((details.get(game.appid) or {}).get("name") or "").strip()
                if not name:
                    continue
                game.localized_name = name
                resolver.store(game.appid, language, name)     # 也进名字缓存
                resolved += 1
                if live:
                    self._post(lambda g=game: self._update_game_row(g))
            if details:
                resolver.save()
        return resolved

    def _warn_offline(self, reason: str):
        """需要联网但没有网络时的提示（一个会话只提示一次）。"""
        if self._offline_warned:
            self.set_status(f"{reason}需要联网，当前没有网络：已跳过")
            return
        self._offline_warned = True
        again = messagebox.askretrycancel(
            "没有网络连接",
            f"{reason}需要联网，但现在连不上 Steam 的服务器。\n\n"
            "点「重试」再试一次；点「取消」就先离线用 ——\n"
            "游戏列表、已有缓存的成就、存档管理都照常可用，\n"
            "只是中文名和成就图标会暂时留空。")
        if again:
            self.set_status("正在重试联网…")
            self._background_name_pass(self.games)
            if self.current is not None:
                self._prefetch_icons(self.current)
        else:
            self.set_status(f"{reason}需要联网，当前没有网络：已跳过（离线可用）")
            self._offline_warned = False        # 下次真需要时还能再提醒

    def _resolver(self) -> storedata.NameResolver:
        """统一的商店接口客户端：带上 config.json 里配置的代理。"""
        return storedata.NameResolver(self.tool_root,
                                      proxy=str(self.store.get("proxy") or ""))

    def set_proxy(self):
        """（界面入口已删除，保留方法给将来复用。）

        代理仍可从 ``config.json`` 的 ``proxy`` 字段配置，联网取名字时会自动带上。
        """
        return

    def _background_name_pass(self, games: List[steam.SteamGame]):
        """列表出来之后，在后台把还缺中文名的游戏补上（并行、失败记 3 天）。"""
        missing = [g for g in games if not g.is_tool and not g.localized_name]
        if not missing:
            return

        def work():
            if not storedata.is_online():
                return -1                       # 明确离线
            try:
                got = self._resolve_names(missing, live=True, network=True)
            except Exception:  # noqa: BLE001 取名字失败不能影响别的功能
                got = 0
            # 一个都没拿到，多半是网络问题（TCP 通但请求被挡/超时）
            return -1 if not got else got

        def done(count):
            if count == -1:
                self._warn_offline("获取游戏中文名")
                return
            if not count:
                return
            # 名字变了，排序键也变了：这时才重排一次，行不会在扫描过程中跳
            self.refresh_tree()
            self.set_status(f"已补齐 {count} 个游戏的中文名")

        threading.Thread(target=lambda: self._post(lambda: done(work())), daemon=True).start()

    def _apply_cache(self, game: steam.SteamGame, payload: Dict):
        items = []
        for raw in payload.get("achievements", []):
            icon_path = str(raw.get("icon_path") or "")
            if icon_path and not os.path.isfile(icon_path):
                icon_path = ""
            items.append(steamapi.Achievement(
                api_name=raw.get("api_name", ""),
                display_name=raw.get("display_name", ""),
                description=raw.get("description", ""),
                hidden=bool(raw.get("hidden")),
                unlocked=bool(raw.get("unlocked")),
                unlock_time=int(raw.get("unlock_time") or 0),
                icon_path=icon_path,
                icon_hash=str(raw.get("icon_hash") or ""),
                percent=(float(raw["percent"]) if raw.get("percent") is not None else None),
            ))
        self._adopt_achievements(game, items)
        game.probed = True

    def _adopt_achievements(self, game: steam.SteamGame,
                            items: List[steamapi.Achievement]) -> List[steamapi.Achievement]:
        """把一批新到的成就对象装到 ``game`` 上，并**带上已知的全球解锁率**。

        为什么必须走这一步：探测、解锁、回退全都跑在子进程里，worker 返回的是一批
        **全新的** ``Achievement`` 对象，而 worker 根本不关心稀有度 ——
        它们的 ``percent`` 全是 ``None``。要是直接 ``game.achievements = items``，
        稀有度就被一笔抹掉，表现就是：

        > 选了「稀有成就」筛选，解锁一个成就之后整个列表空了
        > （``is_rare_percent(None)`` 全为 False，筛完一条不剩）

        更糟的是紧接着的 ``_cache_probe`` 会把 ``percent: null`` 写进探测缓存，
        把落盘的数据也一起毁掉。

        所以这里先把百分比补回去，再换上去。来源优先级：

        1. **被替换掉的旧对象**（最准，就是屏幕上刚显示的那份）；
        2. ``raritycache.json``（旧对象没有时兜底，也能救回被旧版本写坏的缓存）。
        """
        items = list(items)
        missing = [i for i in items if getattr(i, "percent", None) is None]
        if missing:
            known: Dict[str, float] = {}
            for old in (game.achievements or []):
                pct = getattr(old, "percent", None)
                if pct is not None:
                    known[str(old.api_name)] = pct
            cached = None
            for item in missing:
                pct = known.get(str(item.api_name))
                if pct is None:
                    if cached is None:
                        cached = self.rarity.cached(game.appid) or {}
                    pct = cached.get(str(item.api_name))
                if pct is not None:
                    item.percent = pct
        game.achievements = items
        return items

    def _on_games_scanned(self, games: List[steam.SteamGame]):
        # 全部加载完毕后才统一排序（扫描过程中是边扫边显示，顺序是发现顺序）
        self.games = sort_games(games)
        self.stop_pulse()
        self.set_progress(100, "完成")
        self.refresh_tree()
        perfect = sum(1 for g in games if g.probed and g.perfect)
        localized = sum(1 for g in games if g.localized_name)
        note = f"，其中 {perfect} 个已全成就（沿用缓存）" if perfect else ""
        naming = f"，{localized} 个已用中文名" if localized else "（未获取到本地化名，显示英文名）"
        self.set_status(f"扫描完成，共 {len(games)} 个条目{note}{naming}")
        self.clear_progress_later()      # 1.6 秒后收起来；期间有新任务就不收
        # 还缺中文名的在后台并行补（不挡扫描，也不会每次启动都重来）
        self._background_name_pass(games)
        # 风险检测放到后面在后台慢慢补，不挡扫描
        self._background_risk_pass()
        if self._reprobe_after_scan:
            # 用户点了「重新扫描」：缓存只用来先把界面填满，
            # 紧接着**逐个真探测一遍**（不再走「只补没探过的」那条捷径）
            self._reprobe_after_scan = False
            self.set_status(f"扫描完成，共 {len(games)} 个条目 —— 正在重新探测全部成就…")
            self.after(400, lambda: self.probe_all(force=True))
            return
        # 启动/换目录：缓存先出内容，剩下的在后台**持续探测**补齐
        self._start_backfill_probe()

    def _start_backfill_probe(self):
        """扫描完成后的「持续探测」：把还没探测过的游戏一个个补上。

        只补**玩家真的玩过**的（时长 > 0）且不是工具类，按玩得最多→最近玩过的顺序，
        一次探测一个、探完就更新那一行；没玩过的等你点开时再按需探测，
        免得为一个从没启动过的运行库白开子进程。
        """
        queue = [g for g in self.games
                 if not g.is_tool and not g.probed and int(g.playtime_minutes or 0) > 0]
        if os.environ.get("SAT_NO_BACKFILL"):
            return          # 截图/测试时用：别让后台探测拖住界面
        if not steam.is_steam_running():
            return          # 后台自动补齐不弹窗打扰，等用户自己点探测时再提示
        queue.sort(key=lambda g: (-int(g.playtime_minutes or 0), -int(g.last_played or 0)))
        if len(self.games) > 400:
            queue = queue[:60]           # 库特别大时只补最常玩的一批
        self._backfill = queue
        if not queue or not self.client.available:
            return
        self._backfill_probe_next()

    def _backfill_probe_next(self):
        self._backfill = getattr(self, "_backfill", [])
        while self._backfill:
            game = self._backfill.pop(0)
            if game.probed or game.is_tool or self._cancelled:
                continue
            if self._busy:
                # 用户正好在做别的（探测/解锁/重扫）：等一会儿再接着补，
                # 否则 _probe_games 会因为忙碌直接返回，整条链就断了
                self._backfill.insert(0, game)
                self.after(800, self._backfill_probe_next)
                return
            left = len(self._backfill)
            self.set_status(f"后台持续探测：{game.display_name}"
                            + (f"（还有 {left} 个）" if left else ""))
            self._probe_games([game], then=self._backfill_probe_next, silent=True, light=True)
            return
        # 全部补完：这时才重排一次列表，避免探测过程中行来回跳
        if not self._cancelled:
            self.refresh_tree()
            self.set_status(f"扫描与后台探测完成，共 {len(self.games)} 个条目")

    def _background_risk_pass(self):
        """后台补齐还没做过风险检测的游戏。

        风险检测要扫安装目录，几百个游戏会很慢，所以放到扫描完成之后、
        在后台一个个做，做完一个刷新一行。游戏特别多时只做前面一批，
        其余的等用户点开时再按需检测。
        """
        pending = [g for g in self.games if g.risk is None and not g.is_tool]
        if not pending:
            return
        pending = pending[:12]             # 后台只补一小批；其余点开时按需检测
        self.set_status(f"正在后台检测风险（0/{len(pending)}）…")

        def work():
            done = 0
            for game in pending:
                if self._cancelled:
                    break
                try:
                    report = risk.analyze(game.appid, game.name, game.install_path,
                                          scan_files=bool(game.install_path))
                except Exception:
                    continue
                self.store.set_risk(game.appid, report.to_dict())
                game.risk = report
                done += 1
                self._post(lambda g=game: self._refresh_risk_row(g))
                self.set_status(f"正在后台检测风险（{done}/{len(pending)}）…")
            self.store.save_cache()
            return done

        def done(count):
            self.set_status(f"风险检测完成，共 {count} 个")
            if self.current is not None:
                self._show_detail(self.current)

        threading.Thread(
            target=lambda: (work(), self._post(lambda: None)),
            daemon=True).start()

    def _refresh_risk_row(self, game: steam.SteamGame):
        self._update_game_row(game)

    def _ensure_risk(self, game: steam.SteamGame):
        """选中某个游戏时，如果它还没有风险判定就补一个（不挡界面）。"""
        if game is None or game.risk is not None or game.is_tool:
            return
        if game.appid in self._risk_pending:
            return
        self._risk_pending.add(game.appid)

        def work():
            try:
                report = risk.analyze(game.appid, game.name, game.install_path,
                                      scan_files=bool(game.install_path))
            except Exception:
                return None
            self.store.set_risk(game.appid, report.to_dict())
            self.store.save_cache()
            return report

        def done(report):
            self._risk_pending.discard(game.appid)
            if report is None:
                return
            game.risk = report
            self._update_game_row(game)
            if self.current is game:
                self._show_detail(game)

        def worker():
            result = work()
            if result is not None:
                self._post(lambda: done(result))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_tree(self):
        previous = self.tree.selection()
        keep = previous[0] if previous else None
        keyword = (self.var_filter.get() or "").strip().lower()
        hide_tools = self.var_hide_tools.get()
        # 马上就要整棵重建（下面会插一遍所有游戏），所以把攒着没插的那批丢掉、
        # 定时器取消掉 —— 否则它 120ms 后触发时会撞上重复 iid。
        if self._flush_job is not None:
            try:
                self.after_cancel(self._flush_job)
            except (tk.TclError, ValueError):
                pass
            self._flush_job = None
        self._pending_rows_games = []
        # 排序规则要一直成立：探测完 / 解锁 / 回退之后，完美游戏要浮到最上面。
        # 但扫描过程中（边扫边显示）不重排，等全部加载完由 _on_games_scanned 统一排。
        if not self._busy:
            self.games = sort_games(self.games)
        self._suppress_select = True
        try:
            self.tree.delete(*self.tree.get_children())
            shown = 0
            for game in self.games:
                if hide_tools and game.is_tool:
                    continue
                if (keyword
                        and keyword not in game.display_name.lower()
                        and keyword not in game.name.lower()
                        and keyword not in str(game.appid)):
                    continue
                shown += 1
                self._insert_game(game)
            self.lbl_count.configure(text=f"{shown} 个")
            if keep and self.tree.exists(keep):
                self.tree.selection_set(keep)
                self.tree.see(keep)
        finally:
            self._suppress_select = False
        self._sync_game_scroll()

    def _sync_game_scroll(self):
        """游戏列表装得下就把滚动条藏起来（免得出现「没沾满还能滚」的滑块）。"""
        vsb = getattr(self, "tree_vsb", None)
        if vsb is None:
            return
        rows = len(self.tree.get_children())
        need = rows * self.px(40) > self.tree.winfo_height() + 2
        mapped = bool(vsb.winfo_ismapped())
        if need and not mapped:
            vsb.pack(side="right", fill="y")
        elif not need and mapped:
            vsb.pack_forget()
            self.tree.yview_moveto(0)

    def _game_row(self, game: steam.SteamGame):
        """算出一行游戏在 Treeview 里要显示的内容（插入与更新共用）。"""
        icon_path = game.assets.get("icon_small") or game.assets.get("icon_large")
        photo = (self.photos.get(("g", game.appid), path=icon_path, size=(self.px(32),) * 2,
                                 fit="cover")
                 if icon_path else self.photos.placeholder((self.px(30),) * 2))
        if game.probed:
            ach_text = f"{game.acquired}/{game.total}" if game.total else "无成就"
            perfect = "✔" if game.perfect else ("—" if not game.total else f"{game.completion:.0%}")
        else:
            ach_text, perfect = "未探测", "?"
        report = game.risk
        tags = []
        if not game.probed:
            tags.append("none")
        elif game.perfect:
            tags.append("perfect")
        if game.is_tool:
            tags.append("tool")
        if report and report.level in ("high", "extreme", "medium"):
            tags.append(f"risk_{report.level}")
        label = game.display_name + ("  [手动]" if game.source == "manual" else "")
        return ("  " + label, photo, (ach_text, perfect,
                                      report.label if report else "—"), tags)

    def _insert_game(self, game: steam.SteamGame):
        label, photo, values, tags = self._game_row(game)
        self.tree.insert("", "end", iid=str(game.appid), text=label, image=photo,
                         values=values, tags=tuple(tags))

    def _on_select_game(self, _event=None):
        if self._suppress_select:
            return
        selection = self.tree.selection()
        if not selection:
            return
        try:
            appid = int(selection[0])
        except ValueError:
            return
        game = next((g for g in self.games if g.appid == appid), None)
        if game is None:
            return
        if self.current is game and self._rendered_appid == appid:
            # 点的还是同一个游戏：什么都不用重做，只需要保证探测/风险后台补齐
            self._ensure_risk(game)
            self._schedule_auto_probe(game)
            return
        changed = getattr(self.current, "appid", None) != appid
        self.current = game
        if changed:
            # 换游戏时把成就列表的筛选和滚动位置都重置，避免带着上一个游戏的状态
            self.achievement_filter = ""
            self._sync_filter_label()
            self.canvas.yview_moveto(0)
        self._show_detail(game)
        self._ensure_risk(game)
        self._ensure_rarity(game)      # 先落缓存里的解锁率，首屏金色就能出来
        self.render_achievements()
        self._rendered_appid = appid
        self._prefetch_icons(game)
        self._prefetch_capsule(game)
        self._schedule_auto_probe(game)

    def _schedule_auto_probe(self, game: steam.SteamGame):
        if self._auto_probe_job is not None:
            try:
                self.after_cancel(self._auto_probe_job)
            except (tk.TclError, ValueError):
                pass
            self._auto_probe_job = None
        if game.probed or game.is_tool or not self.client.available or self._busy:
            return
        self._auto_probe_job = self.after(400, self._auto_probe_now)

    def _auto_probe_now(self):
        self._auto_probe_job = None
        game = self.current
        if game is None or game.probed:
            return
        if self._busy:
            # 流式扫描时列表已经能点了，这时点中的游戏不能因为「忙」被丢掉，
            # 等扫描结束再补探测。
            self._auto_probe_job = self.after(600, self._auto_probe_now)
            return
        self.probe_current(silent=True)

    # -- 详情 --------------------------------------------------------------

    def _prefetch_capsule(self, game: steam.SteamGame):
        """后台下载详情页大图（本地只有小图标时，拉大显示是糊的）。

        先试 Steam 的图床；连不上（国内要加速）就退到小黑盒给的图床地址。
        下好之后重画一次详情页。
        """
        if game is None or self.icons.capsule_path(game.appid):
            return
        if not bool(self.store.get("fetch_icons", True)):
            return
        if not storedata.is_online():
            return
        appid = game.appid
        proxy = str(self.store.get("proxy") or "")

        def work():
            path = ""
            try:
                path = self.icons.fetch_capsule(appid, proxy=proxy)
                if not path:
                    # 兜底：小黑盒的图床（国内直连）
                    detail = heybox_mod.fetch_detail(appid, proxy=proxy)
                    extra = [str(detail.get("image") or "")] if detail else []
                    path = self.icons.fetch_capsule(appid, proxy=proxy, extra_urls=extra)
            except Exception:  # noqa: BLE001 下载失败不重要
                path = ""
            if path and self.current is not None and self.current.appid == appid:
                self._post(lambda: self._show_detail(self.current))

        threading.Thread(target=work, daemon=True).start()

    def _update_cloud_badge(self, game: steam.SteamGame):
        """标题旁边的云存档徽章：支持=绿圈「云」，不支持=红圈「云」。"""
        cached = self._cloud_cache.get(game.appid)
        if cached is None:
            try:
                supported, tip = steam.cloud_status(
                    self.steam_root or "", game.appid, game.name, game.installdir,
                    self.account.account_id)
            except Exception:  # noqa: BLE001 判断失败就当未知
                supported, tip = False, "Steam 云存档：无法判断（读取本地配置失败）"
            self._cloud_cache[game.appid] = supported
            self._cloud_tip = tip
        else:
            supported = cached
            self._cloud_tip = ("Steam 云存档：支持" if supported else "Steam 云存档：不支持 / 未启用")
        self.cloud_badge.delete("all")
        p = self.px
        size = p(20)
        # 做成「细描边 + 同色字」的小徽章：比实心圆 + 黑字精致
        if supported:
            fill, ring, glyph = "#12301f", "#2f7f52", C["ok"]
        else:
            fill, ring, glyph = "#2c1618", "#8a3a42", C["bad"]
        self.cloud_badge.create_oval(p(1), p(1), p(1) + size, p(1) + size,
                                     fill=fill, outline=ring, width=max(1, p(1)))
        self.cloud_badge.create_text(p(1) + size / 2, p(1) + size / 2, text="云",
                                     fill=glyph, font=self.f_tiny)

    def _show_detail(self, game: steam.SteamGame):
        self.lbl_title.configure(text=game.display_name)
        self._update_cloud_badge(game)
        bits = [f"AppID {game.appid}"]
        if game.installdir:
            bits.append(game.installdir)
        if game.size_on_disk:
            bits.append(game.size_text)
        self.lbl_sub.configure(text="   ·   ".join(bits))

        icon_path = game.assets.get("icon_large") or game.assets.get("icon_small")
        size = (self.px(76),) * 2
        # 详情页优先用「下载好的正方形大图」；本地 librarycache 里那 32x32 的小图标
        # 拉到 76 会糊成一片，所以有 capsule 就用 capsule
        capsule = self.icons.capsule_path(game.appid)
        if capsule:
            self.lbl_icon.configure(image=self.photos.get(
                ("gc", game.appid), path=capsule, size=size, fit="cover"))
        elif icon_path:
            self.lbl_icon.configure(image=self.photos.get(
                ("gl", game.appid), path=icon_path, size=size, fit="contain",
                background=(30, 38, 50)))
        else:
            self.lbl_icon.configure(image=self.photos.placeholder(size))

        if game.probed:
            pct = game.completion * 100
            self.prog_game.set(pct)
            if game.total:
                self.lbl_prog.configure(text=f"{game.acquired}/{game.total}  ({pct:.0f}%)"
                                            + ("  已全成就 ✔" if game.perfect else ""))
            else:
                self.lbl_prog.configure(text="该游戏没有成就（试玩版 / 工具类）")
        else:
            self.prog_game.set(0)
            self.lbl_prog.configure(text="尚未探测")

        report = game.risk or risk.analyze(game.appid, game.name, game.install_path,
                                           scan_files=False)
        game.risk = report
        self.lbl_risk.configure(text=report.label, fg=report.color)
        self.lbl_verdict.configure(text=f"{report.badge}    {report.ban_verdict}")

    # -- 成就列表 ----------------------------------------------------------

    def render_achievements(self, keep_view: bool = False):
        """按当前筛选条件把成就交给列表绘制。"""
        game = self.current
        self._rendered_appid = game.appid if game is not None else None
        if game is None:
            self.rows = []
            self.canvas.set_items([], "请先在左侧选择一个游戏")
            self._update_counters()
            return
        if not game.achievements:
            if not game.probed:
                message = ("尚未探测成就\n\n点击上方「重新探测」读取该游戏的成就列表"
                           if not game.probe_error
                           else f"上次探测失败\n\n{game.probe_error}")
            else:
                # 探测过了、但确实一个成就都没有：试玩版 / 工具类就是这样，
                # 不能再提示「尚未探测」，那是两回事
                message = ("该游戏没有成就\n\n"
                           "已探测完成：这是试玩版 / 工具类，本身不带成就系统，无需再探测")
            self.rows = []
            self.canvas.set_items([], message)
            self._update_counters()
            return

        only_locked = self.var_only_locked.get()
        mode = self.achievement_filter
        items = filter_achievements(game.achievements, mode, only_locked)
        self.rows = items
        if not items:
            if mode == "rare":
                empty = ("没有稀有成就 —— 稀有 = 全球解锁率低于 %d%%。\n"
                         "如果这一列一个都没有，多半是还没取到解锁率数据"
                         "（联网后会自己补上）。" % int(rarity_mod.RARE_THRESHOLD))
            else:
                empty = "当前筛选条件下没有成就"
            self.canvas.set_items([], empty)
        else:
            self.canvas.set_items(items, keep_view=keep_view)
        self._update_counters()
        self._sync_header_check()

    def _on_row_change(self):
        self._update_counters()
        self._sync_header_check()

    # -- 成就图标补齐 ------------------------------------------------------

    def _prefetch_icons(self, game: Optional[steam.SteamGame] = None):
        """给缺图标的成就补图（**并发**）。

        Steam 客户端的 httpcache 里只有「你在客户端里看过」的图标，其余全部拿不到
        （``GetAchievementIcon`` 对隐藏且未解锁的成就只给默认占位图）。所以这里用
        schema 里的图标哈希去公开 CDN 下载，存到 ``iconcache/<appid>/``。

        ⚠ 这是整条链路最慢的一环，历史上踩过两个坑：

        1. **串行下载** —— 一张一张来，100 个成就排大队；
        2. **主机顺序**把 ``cdn.cloudflare.steamstatic.com`` 排在第一位，而它在本机
           TLS 握手直接卡死（~9 秒后超时），于是每张图都先白等 9 秒才回落。

        现在交给 ``IconStore.fetch_many``：并发下载 + 主机健康排序 + 全局熔断，
        切游戏时 ``should_stop`` 立刻叫停，不会出现「切走了后台还在傻等」。
        """
        game = game or self.current
        if game is None or not game.achievements:
            return
        if not bool(self.store.get("fetch_icons", True)):
            return
        appid = game.appid
        pending = [a for a in game.achievements
                   if not a.icon_path and a.icon_hash
                   and (appid, a.icon_hash) not in self._icon_pending]
        if not pending:
            return
        for item in pending:
            self._icon_pending.add((appid, item.icon_hash))
        by_hash: Dict[str, steamapi.Achievement] = {}
        for item in pending:
            by_hash.setdefault(item.icon_hash, item)

        def work():
            def on_each(name, path):
                item = by_hash.get(name)
                if item is not None:
                    item.icon_path = path
                    self._post(self._on_icon_ready)

            try:
                if storedata.is_online():
                    # 图标不单独弹窗（取名字那一步已经提醒过），失败静默等下次重试
                    self.icons.fetch_many(
                        appid, list(by_hash), on_each=on_each,
                        should_stop=lambda: self.current is not game)
            except Exception:  # noqa: BLE001 网络问题不能影响别的功能
                pass
            finally:
                for item in pending:
                    self._icon_pending.discard((appid, item.icon_hash))

        threading.Thread(target=work, daemon=True).start()

    # -- 稀有成就 ----------------------------------------------------------

    def _ensure_rarity(self, game: Optional[steam.SteamGame] = None):
        """给当前游戏的成就补「全球解锁率」—— 稀有成就的金光靠它判定。

        先用磁盘缓存**同步**填一遍（首屏立刻有金光，不用等网络），
        缓存过期或没有时再去后台取，取回来重画一次。
        """
        game = game or self.current
        if game is None or not game.achievements:
            return
        appid = game.appid

        def apply(percents: Dict[str, float]) -> int:
            changed = 0
            for item in game.achievements:
                value = percents.get(item.api_name)
                # 用 getattr 而不是直接取属性：稀有度是锦上添花，
                # 任何没有 percent 字段的对象都不该让它炸掉（测试替身、旧缓存对象）。
                if value != getattr(item, "percent", None):
                    item.percent = value
                    changed += 1
            return changed

        cached = self.rarity.cached(appid)
        if cached is not None:
            apply(cached)
        if appid in self._rarity_pending:
            return
        if not self.rarity.needs_refresh(appid):
            return                      # 缓存还新鲜（失败的话 6 小时内不重试）
        self._rarity_pending.add(appid)

        def runner():
            try:
                data = self.rarity.build_map(appid, allow_network=True)
            except Exception:  # noqa: BLE001 拿不到就不发光，别影响别的功能
                data = {}
            self._post(lambda: self._on_rarity(appid, game, data))

        threading.Thread(target=runner, daemon=True).start()

    def _on_rarity(self, appid: int, game: steam.SteamGame, data: Dict[str, float]):
        self._rarity_pending.discard(appid)
        if not data or self.current is None or self.current.appid != appid:
            return
        changed = 0
        for item in game.achievements:
            value = data.get(item.api_name)
            if value != getattr(item, "percent", None):
                item.percent = value
                changed += 1
        if changed:
            self.render_achievements()
            self.canvas.redraw()
            self.set_status("已更新成就稀有度（金色 = 全球解锁率低于 10%）")

    def _on_icon_ready(self):
        """图标异步到位：合并多次回调，只重画一次。"""
        if self._icon_redraw_job is not None:
            return

        def do():
            self._icon_redraw_job = None
            try:
                self.canvas.redraw()
            except tk.TclError:
                pass

        try:
            self._icon_redraw_job = self.after(150, do)
        except (RuntimeError, tk.TclError):
            pass

    def _empty_state(self, text: str):
        """（保留给别处调用）把空状态交给列表自己画。"""
        self.canvas.set_items([], text)

    def _sync_checkbuttons(self):
        """把勾选状态同步到列表（批量选择后调用）。"""
        self.canvas.redraw()
        self._sync_header_check()

    def _row_tooltip(self, item: steamapi.Achievement) -> str:
        lines = [item.title, "", item.description or "（无描述）", "",
                 f"API 名称：{item.api_name}"]
        if item.hidden:
            lines.append("该成就被标记为隐藏成就")
        lines.append("状态：" + ("✔ 已解锁，一键解锁时会自动跳过" if item.unlocked
                                else "✘ 未解锁，勾选后可解锁"))
        if item.unlocked and item.unlock_time_text:
            lines.append(f"解锁时间：{item.unlock_time_text}")
        pct = rarity_mod.percent_text(getattr(item, "percent", None))
        if pct:
            rare = rarity_mod.is_rare(item.unlocked, getattr(item, "percent", None))
            lines.append(f"全球解锁率：{pct} 的玩家拥有"
                         + ("（稀有成就，已获得 → 金色边框）" if rare else ""))
        elif item.unlocked:
            lines.append("全球解锁率：暂无数据")
        return "\n".join(lines)

    def _on_header_check(self):
        """表头复选框：全选 / 全不选当前列表。"""
        target = bool(self.var_select_all.get())
        for item in self.rows:
            item.selected = target
        self.canvas.redraw()
        self._update_counters()

    def _sync_header_check(self):
        if not hasattr(self, "box_all"):
            return
        total = len(self.rows)
        checked = sum(1 for item in self.rows if item.selected)
        self._suppress_header = True
        try:
            self.var_select_all.set(total > 0 and checked == total)
        finally:
            self._suppress_header = False

    def _update_counters(self):
        game = self.current
        if game is None:
            self.lbl_sel.configure(text="已选 0")
            return
        to_unlock = sum(1 for a in game.achievements if a.selected and not a.unlocked)
        to_rollback = sum(1 for a in game.achievements if a.selected and a.unlocked)
        self.lbl_sel.configure(text=f"已选：解锁 {to_unlock} · 回退 {to_rollback}")
        if hasattr(self, "lbl_table"):
            total = len(game.achievements)
            unlocked = sum(1 for a in game.achievements if a.unlocked)
            if total:
                text = f"共 {total} 个 · 已解锁 {unlocked} · 未解锁 {total - unlocked}"
            elif game.probed:
                text = "该游戏没有成就（试玩版 / 工具类）"
            else:
                text = "尚未探测"
            self.lbl_table.configure(text=text)
        if hasattr(self, "btn_unlock"):
            self.btn_unlock.configure(text=f"一键解锁选中 ({to_unlock})" if to_unlock
                                      else "一键解锁选中")
        if hasattr(self, "btn_rollback"):
            self.btn_rollback.configure(text=f"回退选中 ({to_rollback})" if to_rollback
                                        else "回退选中")

    def set_achievement_filter(self, mode: str):
        """「成就筛选」下拉：只改变**显示范围**，不勾选任何成就。

        mode 取 ""（全部）/ "locked" / "unlocked" / "rare"，默认全部。
        """
        self.achievement_filter = mode if mode in ("locked", "unlocked", "rare") else ""
        self._sync_filter_label()
        self.render_achievements()

    def _sync_filter_label(self):
        labels = {"": "全部", "locked": "未解锁", "unlocked": "已解锁",
                  "rare": "稀有成就"}
        self.btn_select.configure(
            text=f"成就筛选：{labels.get(self.achievement_filter, '全部')}  ▾")

    def open_filter_menu(self):
        """自绘的下拉菜单（原生 tk.Menu 会带一圈浅色边框，很难看）。"""
        # 再点一次按钮 = 收起菜单
        if widgets.PopupMenu._current is not None:
            widgets.PopupMenu._current.close()
            return
        current = self.achievement_filter
        items = [
            {"label": "全部", "checked": current == "",
             "command": lambda: self.set_achievement_filter("")},
            {"label": "未解锁", "checked": current == "locked",
             "command": lambda: self.set_achievement_filter("locked")},
            {"label": "已解锁", "checked": current == "unlocked",
             "command": lambda: self.set_achievement_filter("unlocked")},
            {"label": "稀有成就", "checked": current == "rare",
             "command": lambda: self.set_achievement_filter("rare")},
        ]
        menu = widgets.PopupMenu(
            self, items, font=self.f_body, bg=EL["menu_bg"], border=EL["menu_border"],
            hover=EL["menu_hover"], fg=EL["menu_text"], accent=EL["primary"],
            radius=self.px(8), pad_x=self.px(14), row_h=self.px(32))
        menu.popup(self.btn_select.winfo_rootx(),
                   self.btn_select.winfo_rooty() + self.btn_select.winfo_height() + 2)

    def select_preset(self, mode: str):
        """按状态批量勾选（供程序化调用 / 测试使用，界面上不暴露）。"""
        game = self.current
        if game is None or not game.achievements:
            return
        if mode == "all_locked":
            for a in game.achievements:
                a.selected = not a.unlocked
        elif mode == "all_unlocked":
            for a in game.achievements:
                a.selected = a.unlocked
        elif mode == "none":
            for a in game.achievements:
                a.selected = False
        elif mode == "invert":
            for a in game.achievements:
                a.selected = not a.selected
        self._sync_checkbuttons()
        self._update_counters()

    def _sync_checkbuttons(self):
        self.canvas.redraw()
        self._sync_header_check()

    # -- 探测 --------------------------------------------------------------

    def probe_current(self, silent: bool = False, force: bool = False):
        game = self.current
        if game is None:
            if not silent:
                messagebox.showinfo("提示", "请先在左侧选择一个游戏。")
            return
        self._probe_games([game], then=lambda: self._show_detail(game), silent=silent)

    def probe_game(self, game: steam.SteamGame, force: bool = False, silent: bool = False):
        """探测指定的某个游戏（右键菜单用）。"""
        if game is None:
            return
        self._probe_games([game], then=lambda: self._show_detail(game), silent=silent)

    def probe_all(self, force: bool = False):
        """「全部探测成就」：跳过已全成就的（沿用缓存），但**数字必须和总数对上**。"""
        targets, skipped = probe_targets(self.games, force=force)
        total = len(targets) + len(skipped)          # 可探测总数（不含工具类）
        tools = sum(1 for g in self.games if g.is_tool)
        tail = f"，另跳过 {tools} 个工具类条目" if tools else ""

        if not targets:
            self.refresh_tree()
            self.set_status(f"无需探测：{total} 个游戏都已有缓存"
                            f"（全成就 {len(skipped)} 个沿用缓存）{tail}")
            messagebox.showinfo(
                "提示",
                f"没有需要探测的游戏。\n\n"
                f"共 {total} 个游戏，全部已有缓存，其中 {len(skipped)} 个已全成就"
                f"（不会重复探测）{tail}。\n"
                "如需强制刷新，请对单个游戏点击「重新探测」。")
            return

        # 玩过的优先、没玩过的最后（同组内玩得多的在前）
        targets.sort(key=lambda g: (int(g.playtime_minutes or 0) <= 0,
                                    -int(g.playtime_minutes or 0),
                                    -int(g.last_played or 0), g.name.lower()))
        self._probe_queue = list(targets)
        self._probe_done = 0
        self._probe_total = total
        self._probe_skipped = len(skipped)
        self._probe_tail = tail
        if skipped:
            self.set_status(f"开始探测 {len(targets)} 个游戏（全成就 {len(skipped)} 个沿用缓存，"
                            f"共 {total} 个）…")
        else:
            self.set_status(f"开始**重新探测全部** {len(targets)} 个游戏的成就…")
        self._probe_next_batch()

    def _probe_summary(self) -> str:
        """探测收尾那句话：强制重探和「沿用缓存」两种情况口径不一样。"""
        if self._probe_skipped:
            return (f"探测完成：本次探测 {self._probe_done} 个，"
                    f"沿用缓存 {self._probe_skipped} 个，共 {self._probe_total} 个游戏"
                    f"{self._probe_tail}")
        return f"重新探测完成：全部 {self._probe_done} 个游戏都重新读了一遍成就"

    def _probe_next_batch(self):
        """排队处理：一批 20 个，**一次只开一个探测子进程**，处理一个进一个。"""
        batch = self._probe_queue[:20]
        del self._probe_queue[:20]
        if not batch:
            self.set_status(self._probe_summary())
            return

        def finished():
            self._probe_done += len(batch)
            done = self._probe_skipped + self._probe_done
            if self._probe_queue:
                self.set_status(f"探测进度 {done}/{self._probe_total}，"
                                f"队列还剩 {len(self._probe_queue)} 个…")
                # 批间留 300ms：让界面刷新、系统把上一个子进程彻底回收，避免负载叠高
                self.after(300, self._probe_next_batch)
            else:
                self.set_status(self._probe_summary())

        self._probe_games(batch, then=finished,
                          base=self._probe_skipped + self._probe_done,
                          total=self._probe_total)

    def _probe_games(self, targets: List[steam.SteamGame], then: Optional[Callable] = None,
                     silent: bool = False, light: bool = False,
                     base: int = 0, total: int = 0):
        if not steam.is_steam_running() and not silent:
            # 自动/静默探测（后台补齐）不打扰用户，只有用户主动点探测时才提示
            if not self._ensure_steam_running("探测成就"):
                return
        if not self.client.available:
            if not silent:
                messagebox.showerror(
                    "缺少 steam_api64.dll",
                    "尚未选定可用的 steam_api64.dll。\n\n"
                    "Steam 客户端本身不附带该文件，它随游戏分发。\n"
                    "请确认至少安装了一款使用 Steamworks 的游戏，或手动指定一份。")
            return

        def work():
            done = 0
            errors = []
            with self._api_lock:
                for game in targets:
                    if self._cancelled:
                        break
                    span = total or len(targets)
                    self.set_status(
                        f"正在探测 {game.display_name}（{base + done + 1}/{span}）…")
                    self.set_progress(min(100.0, (base + done) / max(1, span) * 100),
                                      f"{base + done}/{span}")
                    try:
                        items = self._probe_one(game)
                    except Exception as exc:  # noqa: BLE001
                        game.probe_error = str(exc)
                        game.probed = False
                        errors.append(f"{game.display_name}: {exc}")
                    else:
                        # 必须走 _adopt_achievements：worker 回来的对象没有 percent，
                        # 直接赋值会把稀有度抹掉（_cache_probe 还会把 null 写进缓存）
                        self._adopt_achievements(game, items)
                        game.probed = True
                        game.probe_error = ""
                        self._cache_probe(game)
                    done += 1
            return done, errors

        def finished(result):
            done, errors = result
            self.set_progress(0)
            if light:
                # 后台持续探测：只更新这几行，不重建整棵树（否则列表会一直跳）
                for game in targets:
                    self._update_game_row(game)
                if self.current is not None and self.current in targets:
                    self._show_detail(self.current)
                    self._ensure_rarity(self.current)
                    self.render_achievements()
                    self._prefetch_icons(self.current)
            else:
                self.refresh_tree()
                if self.current is not None:
                    self._show_detail(self.current)
                    self._ensure_rarity(self.current)
                    self.render_achievements()
                    self._prefetch_icons(self.current)
            if errors:
                self.set_status(f"探测完成，{len(errors)} 个失败")
                if not silent or len(errors) < len(targets):
                    messagebox.showwarning("部分游戏探测失败", "\n".join(errors[:12]))
            elif not light:
                # 后台持续探测不在这里报「探测完成」——那条链自己会给出总结，
                # 覆盖掉只会让状态栏只剩「共 1 个游戏」这种没信息量的话
                self.set_status(f"探测完成，共 {done} 个游戏")
            if then:
                # ⚠️ then() 必须放在**最后**：调用方要用它把总数口径的总结盖上去
                then()

        # _cancelled 由 _run_async 在真正开始时清零（被拒绝的调用不该动它）
        self._run_async(work, finished, silent=silent)

    def _probe_one(self, game: steam.SteamGame) -> List[steamapi.Achievement]:
        """在独立子进程里探测。

        必须开新进程：steam_api 会把首次 Init 的 appid 锁死在进程内。
        """
        return self.client.probe(game.appid)["achievements"]

    def _cache_probe(self, game: steam.SteamGame) -> None:
        self.store.set_probe(game.appid, {
            # 记录用的是哪种语言：以后语言变了（或旧缓存是韩文/英文的）这条缓存就作废
            "lang": ACHIEVEMENT_LANGUAGE,
            "perfect": game.perfect,
            "achievements": [
                {"api_name": a.api_name, "display_name": a.display_name,
                 "description": a.description, "hidden": bool(a.hidden),
                 "unlocked": bool(a.unlocked), "unlock_time": int(a.unlock_time),
                 "icon_path": a.icon_path, "icon_hash": a.icon_hash,
                 "percent": a.percent}
                for a in game.achievements
            ],
        })

    # -- 解锁 / 回退 -------------------------------------------------------

    def do_unlock(self):
        game = self.current
        if game is None:
            messagebox.showinfo("提示", "请先选择一个游戏。")
            return
        if not game.achievements:
            messagebox.showinfo("提示", "该游戏尚未探测成就，请先点「重新探测」。")
            return
        targets = [a for a in game.achievements if a.selected and not a.unlocked]
        if not targets:
            messagebox.showinfo("提示", "没有勾选任何未解锁的成就。")
            return
        report = game.risk
        warning = ""
        if report and report.level in ("high", "extreme"):
            warning = f"\n\n⚠ 风险提示：{report.ban_verdict}"
        elif report:
            warning = f"\n\n风险等级：{report.label}"
        if not messagebox.askyesno(
            "确认解锁",
            f"游戏：{game.display_name}\n"
            f"将解锁 {len(targets)} 个成就（已解锁的 {game.acquired} 个会自动跳过）。\n"
            f"写入后 Steam 会同步到云端。{warning}\n\n确定继续吗？"):
            return
        self._write(game, [a.api_name for a in targets], mode="unlock")

    def do_rollback(self):
        game = self.current
        if game is None:
            messagebox.showinfo("提示", "请先选择一个游戏。")
            return
        if not game.achievements:
            messagebox.showinfo("提示", "该游戏尚未探测成就。")
            return
        targets = [a for a in game.achievements if a.selected and a.unlocked]
        if not targets:
            messagebox.showinfo(
                "提示",
                "没有勾选任何已解锁的成就。\n\n"
                "回退需要先用「选择成就 ▾ → 已解锁」或手动勾选绿色的成就。")
            return
        if not messagebox.askyesno(
            "确认回退（撤销解锁）",
            f"游戏：{game.name}\n将撤销 {len(targets)} 个已解锁的成就。\n\n"
            "注意：\n· 这会永久丢失这些成就原本的解锁时间；\n"
            "· 部分联机/服务端统计的游戏可能会把成就重新同步回来；\n"
            "· 该操作无法恢复原来的时间。\n\n确定要继续吗？",
            icon="warning", default="no"):
            return
        self._write(game, [a.api_name for a in targets], mode="rollback")

    def _write(self, game: steam.SteamGame, names: List[str], mode: str):
        if not self.client.available:
            messagebox.showerror("错误", "尚未选定可用的 steam_api64.dll。")
            return
        verb = "解锁" if mode == "unlock" else "回退"
        if not self._ensure_steam_running(f"{verb}成就"):
            return

        def work():
            with self._api_lock:
                self.set_status(f"正在{verb} {len(names)} 个成就…")
                self.set_progress(20)
                data = (self.client.unlock(game.appid, names) if mode == "unlock"
                        else self.client.lock(game.appid, names))
                self.set_progress(80)
            return data["unlock"], data["achievements"]

        def finished(result):
            outcome, items = result
            # 解锁/回退回来的同样是「没有 percent 的新对象」——
            # 不补回来的话，「稀有成就」筛选会在解锁的瞬间整个空掉。
            self._adopt_achievements(game, items)
            game.probed = True
            self._cache_probe(game)
            self.set_progress(0)
            self.refresh_tree()
            self._show_detail(game)
            self.render_achievements()
            ok, failed = len(outcome["ok"]), len(outcome["failed"])
            now_unlocked = sum(1 for a in items if a.unlocked)
            self.set_status(f"{verb}完成：成功 {ok}，失败 {failed}，"
                            f"当前已解锁 {now_unlocked}/{len(items)}")
            extra = ""
            if not outcome["stored"] and ok:
                extra = "\n\n本次写入未能提交到 Steam，请确认 Steam 在线后重试。"
            elif mode == "rollback" and ok:
                extra = "\n\n如果游戏会校验成就，稍后可能被服务器同步回来，属正常现象。"
            messagebox.showinfo(f"{verb}完成",
                                f"成功 {ok} 个，失败 {failed} 个。\n"
                                f"当前进度：{now_unlocked}/{len(items)}{extra}")

        self._run_async(work, finished)

    # -- 游戏右键菜单 ------------------------------------------------------

    def _game_at_event(self, event) -> Optional[steam.SteamGame]:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        return next((g for g in self.games if str(g.appid) == iid), None)

    def _on_game_menu(self, event):
        """右键游戏：先把这一行高亮出来（和左键点一下一样），再弹菜单。"""
        game = self._game_at_event(event)
        if game is None:
            return
        self.tree.selection_set(str(game.appid))
        self._on_select_game()

        has_dir = bool(game.install_path) and os.path.isdir(game.install_path)
        items = [
            {"label": "打开安装目录", "enabled": has_dir,
             "command": lambda: self.open_game_dir(game)},
            {"label": "打开存档目录", "command": lambda: self.open_save_dir(game)},
            {"separator": True},
            {"label": f"复制 AppID（{game.appid}）",
             "command": lambda: self._copy_text(str(game.appid), "AppID")},
        ]
        if game.install_path:
            items.append({"label": "复制安装路径",
                          "command": lambda: self._copy_text(game.install_path, "安装路径")})
        items += [
            {"separator": True},
            {"label": "重新探测成就", "command": lambda: self.probe_game(game, force=True)},
            {"label": "存档管理", "command": self.open_save_manager},
        ]
        menu = widgets.PopupMenu(
            self, items, font=self.f_small, bg=EL["menu_bg"], border=EL["menu_border"],
            hover=EL["menu_hover"], fg=EL["menu_text"], accent=EL["primary"],
            radius=self.px(8), pad_x=self.px(14), row_h=self.px(30))
        menu.popup(event.x_root, event.y_root)

    def open_game_dir(self, game: steam.SteamGame):
        """打开游戏的安装目录（在资源管理器里）。"""
        path = game.install_path
        if not path or not os.path.isdir(path):
            messagebox.showinfo("找不到目录",
                                f"「{game.display_name}」的安装目录不存在或已被移动。\n\n{path}",
                                parent=self)
            return
        self._reveal(path)

    def open_save_dir(self, game: steam.SteamGame):
        """打开该游戏的存档目录（读不到就提示）。"""
        self.set_status(f"正在定位「{game.display_name}」的存档目录…")

        def work():
            locations = list(saves_mod.discover_saves(
                appid=game.appid, game_name=game.name, installdir=game.installdir,
                install_path=game.install_path, steam_root=self.steam_root or "",
                account_id=self.account.account_id,
                custom_paths=self.store.custom_save_paths(game.appid)))

            def pick():
                for loc in locations:
                    if loc.path and os.path.isdir(loc.path):
                        self._reveal(loc.path)
                        self.set_status(f"已打开存档目录：{loc.path}")
                        return
                messagebox.showinfo(
                    "没有找到存档",
                    f"没有在常见位置找到「{game.display_name}」的存档。\n\n"
                    "可以打开「存档管理」手动添加存档路径。", parent=self)
                self.set_status("没有找到该游戏的存档目录")

            try:
                self.after(0, pick)
            except (RuntimeError, tk.TclError):
                pass

        self.run_detached(work, quiet=True)

    def _reveal(self, path: str):
        """在资源管理器里打开目录（或选中文件）。"""
        try:
            if os.path.isdir(path):
                os.startfile(path)                       # noqa: S606 Windows 专用
            elif os.path.isfile(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                messagebox.showinfo("找不到路径", f"路径不存在：\n\n{path}", parent=self)
        except OSError as exc:
            messagebox.showwarning("打不开", f"{exc}\n\n{path}", parent=self)

    def _copy_text(self, text: str, what: str):
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            return
        self.set_status(f"已复制{what}：{text}")

    # -- 存档管理 ----------------------------------------------------------

    def open_save_manager(self):
        game = self.current
        if game is None:
            messagebox.showinfo("提示", "请先在左侧选择一个游戏。")
            return
        from .ui_saves import SaveDialog

        existing = getattr(self, "_save_dialog", None)
        if existing is not None and existing.winfo_exists():
            if getattr(existing, "game_appid", None) == game.appid:
                existing.lift()
                existing.focus_set()
                return
            existing.destroy()
        self._save_dialog = SaveDialog(self, game)

    # -- 风险说明 ----------------------------------------------------------

    def center_on_parent(self, window: tk.Misc, width: int, height: int) -> None:
        """把窗口摆到**屏幕正中心**（不是相对主窗口）。

        名字保留是为了不改所有调用点；行为已改成屏幕居中：
        主窗口可能被拖到任意位置，相对主窗口居中就会跟着偏。
        """
        try:
            window.update_idletasks()
            screen_w = window.winfo_screenwidth()
            screen_h = window.winfo_screenheight()
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 2)
            window.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            window.geometry(f"{width}x{height}")

    def show_risk_help(self):
        p = self.px
        dialog = tk.Toplevel(self)
        dialog.title("风险说明")
        dialog.configure(bg=C["panel"])
        dialog.transient(self)
        self.center_on_parent(dialog, p(780), p(660))
        dialog.minsize(p(620), p(480))

        tk.Label(dialog, text="VAC 与「一键成就」的风险说明", bg=C["panel"], fg=C["text"],
                 font=self.f_title).pack(anchor="w", padx=p(20), pady=(p(18), p(10)))
        text = tk.Text(dialog, bg=C["panel2"], fg=C["text"], relief="flat", wrap="word",
                       padx=p(16), pady=p(14), font=self.f_body, insertbackground=C["text"],
                       highlightthickness=0, spacing1=2, spacing3=2)
        text.pack(fill="both", expand=True, padx=p(20), pady=(0, p(14)))

        lines = [
            ("结论：VAC 不会因为解锁成就而封禁", True),
            ("", False),
            (risk.VAC_EXPLANATION, False),
            ("", False),
            ("本工具通过 Steam 官方开放的统计接口（ISteamUserStats）写入成就，"
             "这与游戏自己在运行时解锁走的是同一条通道，不涉及内存篡改、注入或修改游戏进程，"
             "因此不会触发 VAC 的检测逻辑。", False),
            ("", False),
            ("真正需要担心的三种情况", True),
            ("", False),
            ("1. 服务端权威统计的游戏", True),
            ("   例如 GTA V（GTA Online）、Destiny 2、Warframe、Path of Exile、"
             "绝地求生、Apex 英雄等。成就与战绩由厂商服务器保存校验，本地写入会被回滚，"
             "部分厂商还会对异常数据做出账号处罚。", False),
            ("", False),
            ("2. 使用内核级反作弊的竞技游戏", True),
            ("   例如 Riot Vanguard、腾讯 ACE、nProtect GameGuard、XIGNCODE3、Ricochet 等。", False),
            ("", False),
            ("3. 用户协议层面", True),
            ("   部分厂商在协议中禁止第三方工具修改游戏数据，与 VAC 无关但存在账号风险。", False),
            ("", False),
            ("关于「回退」", True),
            ("   回退同样走官方统计接口（ClearAchievement），不会触发 VAC。"
             "但撤销后原有的解锁时间无法恢复。", False),
            ("", False),
            ("风险等级", True),
            ("", False),
        ]
        for _level, (label, _color, advice) in riskdb.LEVELS.items():
            lines.append((f"  ● {label}：{advice}", False))
        lines.extend([
            ("", False),
            ("判定依据 = 内置知识库 + 游戏安装目录中的反作弊组件扫描 + 是否自带 steam_api64.dll。",
             False),
            ("", False),
            ("使用建议", True),
            ("", False),
            ("  · 优先只对单机 / 离线游戏使用；", False),
            ("  · 操作前请完全退出游戏，并确认 Steam 在线；", False),
            ("  · 高风险与极高风险的游戏请自行判断。", False),
        ])
        text.tag_configure("head", foreground=C["accent"], font=self.f_h2,
                           spacing1=8, spacing3=4)
        text.tag_configure("body", foreground=C["text"])
        for content, is_head in lines:
            text.insert("end", content + "\n", "head" if is_head else "body")
        text.configure(state="disabled")
        self._button(dialog, "知道了", dialog.destroy, "primary").pack(
            side="right", padx=p(20), pady=(0, p(18)))

    # -- 手动添加 ----------------------------------------------------------

    def open_manual_dialog(self):
        p = self.px
        dialog = tk.Toplevel(self)
        dialog.title("手动添加游戏")
        dialog.configure(bg=C["panel"])
        dialog.transient(self)
        dialog.grab_set()
        self.center_on_parent(dialog, p(660), p(430))
        dialog.resizable(False, False)

        tk.Label(dialog, text="手动添加游戏", bg=C["panel"], fg=C["text"],
                 font=self.f_title).pack(anchor="w", padx=p(20), pady=(p(18), p(6)))
        tk.Label(dialog,
                 text="适用于未出现在 Steam 清单中的游戏。\n"
                      "填写 AppID，或直接选择游戏目录 / exe —— 工具会自动识别。",
                 bg=C["panel"], fg=C["muted"], justify="left",
                 font=self.f_small).pack(anchor="w", padx=p(20))

        row = tk.Frame(dialog, bg=C["panel"])
        row.pack(fill="x", padx=p(20), pady=(p(16), p(6)))
        tk.Label(row, text="AppID", bg=C["panel"], fg=C["text"], width=7, anchor="w",
                 font=self.f_body).pack(side="left")
        var_appid = tk.StringVar()
        entry = tk.Entry(row, textvariable=var_appid, bg=C["panel2"], fg=C["text"],
                         insertbackground=C["text"], relief="flat", highlightthickness=1,
                         highlightbackground=C["border"], highlightcolor=C["accent"],
                         font=self.f_body)
        entry.pack(side="left", fill="x", expand=True, ipady=p(5))
        entry.focus_set()

        row2 = tk.Frame(dialog, bg=C["panel"])
        row2.pack(fill="x", padx=p(20), pady=p(6))
        tk.Label(row2, text="路径", bg=C["panel"], fg=C["text"], width=7, anchor="w",
                 font=self.f_body).pack(side="left")
        var_path = tk.StringVar()
        tk.Entry(row2, textvariable=var_path, bg=C["panel2"], fg=C["text"],
                 insertbackground=C["text"], relief="flat", highlightthickness=1,
                 highlightbackground=C["border"], highlightcolor=C["accent"],
                 font=self.f_body).pack(side="left", fill="x", expand=True, ipady=p(5))

        status = tk.Label(dialog, text="", bg=C["panel"], fg=C["muted"], font=self.f_small,
                          justify="left", wraplength=p(610), anchor="w")
        status.pack(fill="x", padx=p(20), pady=(p(4), 0))

        preview = tk.Frame(dialog, bg=C["panel2"])
        preview.pack(fill="x", padx=p(20), pady=(p(10), 0))
        lbl_preview = tk.Label(preview, text="等待识别…", bg=C["panel2"], fg=C["muted"],
                               font=self.f_small, anchor="w", justify="left",
                               padx=p(12), pady=p(10))
        lbl_preview.pack(fill="x")

        def update_preview(*_a):
            raw = var_appid.get().strip()
            if raw.isdigit():
                appid = int(raw)
                known = next((g for g in self.games if g.appid == appid), None)
                name = steam.app_name_from_registry(appid)
                if known:
                    lbl_preview.configure(text=f"✔ 已识别：{known.name}（已在列表中）", fg=C["ok"])
                elif name:
                    lbl_preview.configure(text=f"✔ 已识别：{name}", fg=C["ok"])
                else:
                    lbl_preview.configure(text=f"AppID {appid}：本机没有名称缓存", fg=C["warn"])
            else:
                lbl_preview.configure(text="等待识别…（填写 AppID 或选择目录）", fg=C["muted"])

        var_appid.trace_add("write", update_preview)

        def browse_dir():
            chosen = filedialog.askdirectory(title="选择游戏安装目录")
            if chosen:
                var_path.set(chosen)
                self._fill_appid(var_appid, chosen, status)

        def browse_exe():
            chosen = filedialog.askopenfilename(
                title="选择游戏可执行文件",
                filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")])
            if chosen:
                var_path.set(chosen)
                self._fill_appid(var_appid, chosen, status)

        btns = tk.Frame(dialog, bg=C["panel"])
        btns.pack(fill="x", padx=p(20), pady=(p(10), 6))
        self._button(btns, "选择目录…", browse_dir, "ghost", font=self.f_small).pack(side="left")
        self._button(btns, "选择 exe…", browse_exe, "ghost", font=self.f_small).pack(
            side="left", padx=p(8))

        def confirm():
            raw = var_appid.get().strip()
            path = var_path.get().strip()
            appid: Optional[int] = None
            if raw.isdigit():
                appid = int(raw)
            elif raw:
                import re as _re
                found = _re.search(r"(?:store\.steampowered\.com/app/|^)(\d{3,8})", raw)
                if found:
                    appid = int(found.group(1))
                    var_appid.set(str(appid))
                else:
                    status.configure(text="AppID 只能填数字，或形如 "
                                          "https://store.steampowered.com/app/1145350 的链接。",
                                     fg=C["bad"])
                    return
            if appid is None and path:
                status.configure(text="正在从所选路径识别 AppID…", fg=C["muted"])
                dialog.update_idletasks()
                appid = steam.detect_appid_from_path(path, self.games, deep=True)
                if appid:
                    var_appid.set(str(appid))
                else:
                    status.configure(
                        text="在所选目录里没有找到 steam_appid.txt，也无法匹配到已安装游戏。\n"
                             "请手动填写 AppID（Steam 商店链接里的那串数字）。", fg=C["bad"])
                    return
            if appid is None:
                status.configure(text="请填写 AppID，或选择游戏的安装目录 / exe。", fg=C["bad"])
                return
            if any(g.appid == appid for g in self.games):
                # 已经在列表里：没什么可加的，直接关掉对话框并在主界面选中它
                # （以前是在对话框里提示一句、等 400ms 再关，看着就像「点了没反应」）
                known = next(g for g in self.games if g.appid == appid)
                dialog.destroy()
                self._select_appid(appid)
                self.set_status(f"{known.display_name}（AppID {appid}）已经在列表里，已为你选中")
                return
            self.store.add_manual(appid)
            name = steam.app_name_from_registry(appid) or f"App {appid}"
            game = steam.SteamGame(appid=appid, name=name, source="manual",
                                   install_path=path if os.path.isdir(path) else "")
            game.assets = steam.game_assets(self.steam_root, appid) if self.steam_root else {}
            game.risk = risk.analyze(appid, game.name, game.install_path)
            if self.steam_root:
                self.store.set_risk(appid, game.risk.to_dict())
            self.games.append(game)
            self.games = sort_games(self.games)
            self.refresh_tree()
            dialog.destroy()
            self._select_appid(appid)
            self.set_status(f"已添加 {name}（AppID {appid}），正在探测成就…")

        footer = tk.Frame(dialog, bg=C["panel"])
        footer.pack(fill="x", padx=p(20), pady=(p(8), p(18)))
        self._button(footer, "确定添加", confirm, "primary").pack(side="right")
        self._button(footer, "取消", dialog.destroy, "ghost").pack(side="right", padx=p(8))
        dialog.bind("<Return>", lambda _e: confirm())

    def _fill_appid(self, var: tk.StringVar, chosen: str, status: tk.Label):
        status.configure(text="正在识别…", fg=C["muted"])
        status.update_idletasks()
        appid = steam.detect_appid_from_path(chosen, self.games, deep=True)
        if appid:
            var.set(str(appid))
            name = steam.app_name_from_registry(appid)
            status.configure(text=f"✔ 已识别 AppID {appid}" + (f"：{name}" if name else ""),
                             fg=C["ok"])
        else:
            status.configure(text="没能从该路径识别出 AppID。请手动填写（Steam 商店链接里有）。",
                             fg=C["warn"])

    def _select_appid(self, appid: int):
        iid = str(appid)
        if not self.tree.exists(iid):
            self.var_filter.set("")
            self.refresh_tree()
        if self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.see(iid)
            self._on_select_game()

    # -- 其它 --------------------------------------------------------------

    def pick_steam_root(self):
        chosen = filedialog.askdirectory(title="选择 Steam 安装目录（包含 steamapps 的目录）")
        if not chosen:
            return
        if not steam._looks_like_steam(chosen):
            if not messagebox.askyesno("确认目录",
                                       "该目录下没有找到 steam.exe 或 steamapps 文件夹。\n仍要使用它吗？"):
                return
        self.store.set("steam_root", chosen)
        self.store.save_config()
        self.steam_root = chosen
        self.libraries = steam.library_folders(chosen)
        self.httpcache = steam.HttpCache(chosen)
        self.account = steam.current_account(chosen)
        self.client.configure(steam_root=chosen, language=ACHIEVEMENT_LANGUAGE)
        self.lbl_steam.configure(text=f"Steam: {chosen}")
        self._sync_account_label()
        self._prepare_api()
        self.scan_games()

    def pick_dll(self):
        chosen = filedialog.askopenfilename(
            title="选择 steam_api64.dll",
            filetypes=[("steam_api64.dll", "steam_api64.dll"), ("DLL", "*.dll"),
                       ("所有文件", "*.*")])
        if not chosen:
            return
        ok, detail = steamapi.validate_dll(chosen)
        if not ok:
            messagebox.showerror("不可用", f"该文件不能用于本工具：\n\n{detail}")
            return
        self.client.set_dll(chosen)
        self.store.set("steam_api_dll", chosen)
        self.store.save_config()
        self.lbl_dll.configure(text=f"steam_api64.dll {self.client.dll_version}")
        self.set_status(f"已选定 {chosen}")

    def _on_close(self):
        self._cancelled = True
        for job in (self._auto_probe_job, self._search_job, self._flush_job,
                    self._account_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except (tk.TclError, ValueError):
                    pass
        self.destroy()


def run(tool_root: str, resource_root: str = "") -> int:
    # 单实例：启动器（bat / vbs / 桌面快捷方式）点第二次时，不再开第二个窗口，
    # 而是把已经在跑的那个窗口叫到前面来
    from . import single
    if not single.acquire():
        single.focus_existing()
        return 0

    # 必须在建 Tk 根窗口之前开 DPI 感知，否则窗口会被系统位图拉伸而发虚
    scale = dpi.enable_dpi_awareness()

    # 只支持 64 位解释器：steam_api64.dll 是 64 位的，32 位 Python 根本加载不了。
    # Windows 目前就三种架构（x86/x64/ARM64），ARM64 上也要跑 x64 版 Python。
    if struct.calcsize("P") * 8 == 32:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "需要 64 位 Python",
            "本工具只支持 64 位 Windows（x64 或 ARM64）。\n\n"
            "成就功能依赖 64 位的 steam_api64.dll，32 位 Python 无法加载它。\n"
            "请安装 64 位的 Python 后重新运行；32 位 Windows 用不了这个工具。")
        root.destroy()
        return 3

    if not gdiimage.gdiplus_available():
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("缺少 gdiplus.dll", "无法初始化 GDI+，图片显示功能不可用。")
        root.destroy()
        return 2
    app = App(tool_root, resource_root, scale=scale)
    app.mainloop()
    return 0
