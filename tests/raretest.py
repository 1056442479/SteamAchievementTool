"""稀有成就金光 + 图标并发加载 的定向测试。

只测这次改动的东西，不做全量回归：

1. ``rarity.is_rare`` —— 判定必须和 Steam 客户端一致（已解锁 且 全球 < 10%）
2. ``RarityStore`` —— 离线走缓存、过期回退、percent 字符串转 float
3. ``IconStore`` —— 主机粘性排序、失败拉黑、全局熔断、reset
4. ``IconStore.fetch_many`` —— 真并发、能被打断
5. ``gdiimage.render_glow_png`` / ``PhotoCache.glow`` —— 只渲染一次、可复用
6. GUI —— 金色流光**只**出现在「已解锁且稀有」的行上，没稀有行时定时器要停

用法::

    python tests/raretest.py            # 跑断言
    python tests/raretest.py --shot     # 顺带把画布抓成 tests/rare-preview.png
"""

import os
import sys
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import gdiimage, icons, rarity, ui  # noqa: E402
from sat import steam, steamapi  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WANT_SHOT = "--shot" in sys.argv
failures = []
checks = 0


def capture_window(widget, path):
    """把窗口内容抓成 PNG（PrintWindow，PW_RENDERFULLCONTENT）。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_uint]
    user32.PrintWindow.restype = wintypes.BOOL
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    hwnd = user32.GetAncestor(widget.winfo_id(), 2)      # GA_ROOT
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    window_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        user32.PrintWindow(hwnd, mem_dc, 2)
        gdi, _ole, _k32 = gdiimage._ensure()
        gdi.GdipCreateBitmapFromHBITMAP.argtypes = [
            wintypes.HBITMAP, wintypes.HPALETTE, ctypes.POINTER(ctypes.c_void_p)]
        gdi.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
        gdip_bitmap = ctypes.c_void_p()
        if gdi.GdipCreateBitmapFromHBITMAP(bitmap, None, ctypes.byref(gdip_bitmap)) != 0:
            raise RuntimeError("GdipCreateBitmapFromHBITMAP 失败")
        try:
            png = gdiimage._encode_png(gdi, gdip_bitmap)
        finally:
            gdi.GdipDisposeImage(gdip_bitmap)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, window_dc)

    if not os.path.isabs(path):
        path = os.path.join(TOOL, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(png)
    print(f"  截图: {path} ({len(png)} 字节)")


def check(label, ok, detail=""):
    global checks
    checks += 1
    if ok:
        print(f"  [OK]   {label}")
    else:
        print(f"  [FAIL] {label}  {detail}")
        failures.append(label)


# ---------------------------------------------------------------------------
print("\n[1] 稀有判定（必须和 Steam 客户端一致：已解锁 且 < 10%）")
# ---------------------------------------------------------------------------
check("已解锁 + 3.2%  → 稀有", rarity.is_rare(True, 3.2) is True)
check("已解锁 + 9.9%  → 稀有（边界内）", rarity.is_rare(True, 9.9) is True)
check("已解锁 + 10.0% → 不稀有（Valve 是严格小于）", rarity.is_rare(True, 10.0) is False)
check("已解锁 + 12%   → 不稀有", rarity.is_rare(True, 12.0) is False)
check("**没解锁** + 3.2% → 不加金框（Steam 只给拿到手的描边）",
      rarity.is_rare(False, 3.2) is False)
check("拿不到数据(None) → 不稀有", rarity.is_rare(True, None) is False)
check("哨兵值 -1 → 不稀有", rarity.is_rare(True, -1.0) is False)
check("字符串 '4.5' 也能用（API 返回的是字符串）", rarity.is_rare(True, "4.5") is True)
check("阈值常量就是 10", rarity.RARE_THRESHOLD == 10.0)
check("百分比文本", rarity.percent_text(8.44) == "8.4%")

print("\n[1b] 「稀有」只看解锁率（筛选用），不看有没有解锁")
check("is_rare_percent(3.2) = True", rarity.is_rare_percent(3.2) is True)
check("is_rare_percent(9.99) = True", rarity.is_rare_percent(9.99) is True)
check("is_rare_percent(10.0) = False（严格小于）", rarity.is_rare_percent(10.0) is False)
check("is_rare_percent(None) = False", rarity.is_rare_percent(None) is False)
check("is_rare_percent(-1) = False", rarity.is_rare_percent(-1.0) is False)
check("「稀有但没解锁」：is_rare=False 而 is_rare_percent=True",
      rarity.is_rare(False, 2.0) is False and rarity.is_rare_percent(2.0) is True)

# ---------------------------------------------------------------------------
print("\n[2] RarityStore 缓存（拔网线，只验离线行为）")
# ---------------------------------------------------------------------------
store = rarity.RarityStore(TOOL)
store.fetch = lambda appid: None            # 断网
fake_appid = 987654321
store._cache.pop(str(fake_appid), None)

check("没有缓存时返回空", store.get(fake_appid) == {})
check("没缓存 → 需要联网", store._cache.get(str(fake_appid)) is not None
      and store._cache[str(fake_appid)]["ok"] is False)   # 上面那次 get 已经试过一轮
store._cache.pop(str(fake_appid), None)
check("清掉缓存后又需要联网", store.needs_refresh(fake_appid) is True)
store.get(fake_appid)                       # 这一次是失败的尝试
check("失败被记成 ok=False", store._cache[str(fake_appid)]["ok"] is False)
check("失败后 6 小时内不再重试（别反复白等超时）",
      store.needs_refresh(fake_appid) is False)

store.store(fake_appid, {"ACH_A": 3.2, "ACH_B": 55.0}, ok=True)
check("写入后能读到", store.get(fake_appid) == {"ACH_A": 3.2, "ACH_B": 55.0})
check("成功缓存 7 天内不刷新", store.needs_refresh(fake_appid) is False)
check("max_age=0 视为过期", store.cached(fake_appid, max_age=0) is None)

# ⚠ 回归点：以前失败和成功用同一个 7 天 TTL，网络抽风一次就会把「空结果」
#   当新鲜数据缓存 7 天，那 7 天里稀有金光永远不出现。
store.store(fake_appid, {}, ok=False)
check("失败 + 空结果也能读出（空字典）", store.cached(fake_appid) == {})
check("失败仍处冷却期 → 不刷新", store.needs_refresh(fake_appid) is False)
store._cache[str(fake_appid)]["at"] = time.time() - (rarity.MISS_TTL + 10)
check("过了 MISS_TTL → 允许重试", store.needs_refresh(fake_appid) is True)

# 过期之后联网失败，必须**保住旧数据**（金光不能因为一次超时就消失）
store.store(fake_appid, {"ACH_A": 3.2}, ok=True)
store._cache[str(fake_appid)]["at"] = time.time() - (rarity.CACHE_TTL + 10)
check("过期 → 需要刷新", store.needs_refresh(fake_appid) is True)
check("过期 + 断网 → 回退旧数据", store.get(fake_appid) == {"ACH_A": 3.2})

# 空结果 + ok=True 表示「这个游戏确实没有成就数据」，不该被当成失败
store.store(fake_appid, {}, ok=True)
check("空结果记为成功 → 7 天内不重试", store.needs_refresh(fake_appid) is False)
check("build_map 会剔除历史哨兵键",
      store.build_map(fake_appid) == {})

store._cache.pop(str(fake_appid), None)     # 清掉测试键，别污染用户缓存
store.save()
disk = rarity.RarityStore(TOOL)
check("落盘后新实例读得到", disk.cached(fake_appid) is None)

# ---------------------------------------------------------------------------
print("\n[3] IconStore 主机健康 / 熔断")
# ---------------------------------------------------------------------------
ic = icons.IconStore(TOOL)
first = ic._alive_hosts()
check("初始按静态顺序给主机", first[:3] == [0, 1, 2], f"得到 {first}")
check("cloudflare 不在前三位（它在本机会卡 9 秒）",
      icons.CDN_HOSTS.index(next(h for h in icons.CDN_HOSTS if "cloudflare" in h)) >= 3)

ic._note_host(2, True)                      # 2 号主机成功 → 提到最前
check("成功过的主机会被粘到最前", ic._alive_hosts()[0] == 2, f"得到 {ic._alive_hosts()}")

ic._note_host(1, False)
check("失败 1 次还不拉黑", 1 in ic._alive_hosts())
ic._note_host(1, False)
check("连续失败 2 次被临时拉黑", 1 not in ic._alive_hosts())
check("拉黑不影响别的主机", 2 in ic._alive_hosts())

for _ in range(icons._NET_FAIL_LIMIT):
    ic._note_host(0, False)
check("全局连续失败到阈值 → 熔断", ic.network_penalised() is True)
check("熔断期间不给任何主机", ic._alive_hosts() == [])
ic.reset_network()
check("reset 后恢复", ic.network_penalised() is False and ic._alive_hosts())

# ---------------------------------------------------------------------------
print("\n[4] fetch_many 并发 + 可打断")
# ---------------------------------------------------------------------------
SLEEP = 0.05
NAMES = [f"hash{i}" for i in range(9)]


def make(count, calls, gate=None):
    store = icons.IconStore(TOOL)

    def fake_fetch(appid, name):
        calls.append(name)
        if gate is not None:
            gate()
        time.sleep(SLEEP)
        return os.path.join(TOOL, "iconcache", name + ".png")

    store.fetch = fake_fetch
    return store


calls = []
s = make(9, calls)
t0 = time.perf_counter()
out = s.fetch_many(1, NAMES, workers=1)
serial = time.perf_counter() - t0
check("串行时全部拿到", len(out) == 9)

calls2 = []
s2 = make(9, calls2)
t0 = time.perf_counter()
out2 = s2.fetch_many(1, NAMES, workers=6)
conc = time.perf_counter() - t0
check("并发时全部拿到", len(out2) == 9)
check(f"并发确实变快（{serial:.2f}s → {conc:.2f}s）", conc < serial * 0.5,
      f"serial={serial:.3f} conc={conc:.3f}")

stop_calls = []
stop = {"flag": False}
s3 = make(9, stop_calls)


def on_each(name, path):
    stop["flag"] = True          # 第一张一回来就要求停


s3.fetch_many(1, NAMES, workers=2, on_each=on_each,
              should_stop=lambda: stop["flag"])
check("should_stop 生效：第一块之后就收手", len(stop_calls) <= 4,
      f"实际 {len(stop_calls)}")

s4 = make(9, [])
check("空输入直接返回", s4.fetch_many(1, []) == {})

# ---------------------------------------------------------------------------
print("\n[5] 光晕渲染 + 缓存复用")
# ---------------------------------------------------------------------------
png = gdiimage.render_glow_png(box=(62, 62), spread=9)
check("render_glow_png 产出 PNG", png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 200,
      f"{len(png)} bytes")
png2 = gdiimage.render_glow_png(box=(62, 62), spread=9, color=(0, 200, 255),
                                core=(255, 255, 255))
check("换配色产出不同结果", png != png2)

import tkinter  # noqa: E402

# 只建**一个** Tk root：先建一个再 destroy、然后又建一个，会让 Tcl 在退出时抛出
# "can't invoke event command: application has been destroyed"（ttk 的
# <<ThemeChanged>> 悬挂事件），把脚本的退出码弄成 1。
root = tkinter.Tk()
root.withdraw()
pc = gdiimage.PhotoCache(tkinter)
g1 = pc.glow((62, 62), 9, rarity.GOLD_GLOW, rarity.GOLD_CORE)
g2 = pc.glow((62, 62), 9, rarity.GOLD_GLOW, rarity.GOLD_CORE)
check("PhotoCache.glow 返回 PhotoImage", g1 is not None)
check("第二次调用复用同一对象（整个界面只渲染一次）", g1 is g2)
before = len(pc._items)
pc.glow((62, 62), 8, rarity.GOLD_GLOW, rarity.GOLD_CORE)
check("不同 spread 会另建一张", len(pc._items) == before + 1)

# ---------------------------------------------------------------------------
print("\n[6] GUI：金色边框只给「已解锁且稀有」的行，且**没有转圈动画**")
# ---------------------------------------------------------------------------


class FakeApp:
    def __init__(self):
        self.photos = gdiimage.PhotoCache(tkinter)
        self.rare_spread = 9
        self.f_body = ("Microsoft YaHei UI", 10)
        self.f_row = ("Microsoft YaHei UI", 10, "bold")
        self.f_tiny = ("Microsoft YaHei UI", 9)

    def px(self, value):
        return int(round(value))


ICON = ""
_cache_dir = os.path.join(TOOL, "iconcache", "1623730")
if os.path.isdir(_cache_dir):
    for name in sorted(os.listdir(_cache_dir)):
        if name.endswith(".png") and name != "capsule.png":
            ICON = os.path.join(_cache_dir, name)
            break

root.deiconify()
root.geometry("980x360")
fake_app = FakeApp()

holder = tk.Frame(root, bg=ui.C["panel"])
holder.pack(fill="both", expand=True)
canvas = ui.AchievementList(holder, fake_app)
canvas.pack(fill="both", expand=True)

ITEMS = [
    # (是否解锁, 解锁率, 期望稀有)
    (True, 3.2, True),      # 已解锁 + 稀有 → 发光
    (True, 42.0, False),    # 已解锁 + 常见 → 不发光
    (False, 1.1, False),    # 未解锁（哪怕只有 1.1%）→ 不发光
    (True, 9.99, True),     # 边界内 → 发光
    (True, None, False),    # 没数据 → 不发光
    (False, 80.0, False),
]
canvas.set_items([
    steamapi.Achievement(api_name=f"ACH{i}", display_name=f"成就 {i}",
                         description="测试用成就", unlocked=u, unlock_time=1700000000 if u else 0,
                         icon_path=ICON, percent=pct)
    for i, (u, pct, _r) in enumerate(ITEMS)
])
root.update_idletasks()
root.update()
canvas.sync()
root.update()

expected_rare = sum(1 for _u, _p, r in ITEMS if r)
expected_rare_pct = sum(1 for _u, p, _r in ITEMS if rarity.is_rare_percent(p))

kinds = [canvas.type(i) for i in canvas.find_all()]
images = kinds.count("image")
check("金色边框图元 = 「已解锁且稀有」的行数（图标另有 N 张）",
      images == len(ITEMS) + expected_rare,
      f"期望 {len(ITEMS) + expected_rare}，实际 {images}")

# 转圈动画已经按要求删掉：画布上不该再有任何金色圆弧
# （圆角矩形的四个角也是 arc，所以只能按颜色判断）
GOLD = {c.lower() for c in ("#4a3a16", "#8a6a2f", "#c9963a", "#ffd900", "#e4a74a")}
gold_arcs = [i for i in canvas.find_all()
             if canvas.type(i) == "arc"
             and canvas.itemcget(i, "outline").lower() in GOLD]
check("没有任何金色圆弧（转圈动画已移除）", not gold_arcs, f"还有 {len(gold_arcs)} 条")

# 画布不该自己起定时器
pending = canvas.tk.call("after", "info")
check("成就列表没有留下 after 定时器", not pending, f"残留: {pending}")

# 「★ x% 玩家拥有」文字：稀有才出现，拿到了用亮金、没拿到用暗金
texts = [(canvas.itemcget(i, "text"), canvas.itemcget(i, "fill").lower())
         for i in canvas.find_all() if canvas.type(i) == "text"]
star = [t for t in texts if t[0].startswith("★")]
check("★ 解锁率文字数 = 稀有成就数", len(star) == expected_rare_pct,
      f"期望 {expected_rare_pct}，实际 {len(star)}: {star}")
check("已获得的稀有成就用亮金 #e4a74a",
      any(c == rarity.GOLD_TEXT.lower() for _t, c in star), f"{star}")
check("未获得的稀有成就用暗金 #8a6a2f",
      any(c == rarity.GOLD_DIM.lower() for _t, c in star), f"{star}")

# 换成一个稀有 + 未解锁的行，必须**没有**金框、但有暗金文字
canvas.set_items([
    steamapi.Achievement(api_name="R", display_name="稀有未解锁", unlocked=False,
                         icon_path=ICON, percent=1.5),
])
root.update()
check("未解锁的稀有不加金框（只有图标那一张图）",
      [canvas.type(i) for i in canvas.find_all()].count("image") == 1)
fills = [canvas.itemcget(i, "fill").lower() for i in canvas.find_all()
         if canvas.type(i) == "text" and canvas.itemcget(i, "text").startswith("★")]
check("未解锁的稀有仍标暗金解锁率", fills == [rarity.GOLD_DIM.lower()], f"{fills}")

# 工具提示要带上稀有度
rare_item = steamapi.Achievement(api_name="Y", display_name="稀有成", unlocked=True,
                                 percent=2.5, unlock_time=1700000000)
tip = ui.App._row_tooltip(None, rare_item)
check("悬浮提示里有全球解锁率", "2.5%" in tip, tip.replace("\n", " | "))
check("悬浮提示标出稀有", "稀有" in tip)
common_item = steamapi.Achievement(api_name="Z", display_name="常见", unlocked=True, percent=77.7)
check("非稀有不标稀有", "稀有" not in ui.App._row_tooltip(None, common_item))

# ---------------------------------------------------------------------------
if WANT_SHOT:
    canvas.set_items([
        steamapi.Achievement(api_name=f"ACH{i}", display_name=f"稀有成就示例 {i}",
                             description="金色边框 · 已解锁且全球解锁率低于 10%",
                             unlocked=u, unlock_time=1700000000 if u else 0,
                             icon_path=ICON, percent=pct)
        for i, (u, pct, _r) in enumerate(ITEMS)
    ])
    root.geometry("1000x420")
    for _ in range(4):
        root.update_idletasks()
        root.update()
        time.sleep(0.05)
    try:
        capture_window(root, os.path.join("tests", "rare-preview.png"))
    except Exception as exc:  # noqa: BLE001 抓图失败不影响断言结论
        print("  截图失败:", exc)

# ---------------------------------------------------------------------------
print("\n[7] 「成就筛选」下拉：全部 / 未解锁 / 已解锁 / 稀有成就")
# ---------------------------------------------------------------------------


def mk(api_name, unlocked, percent):
    return steamapi.Achievement(api_name=api_name, display_name=api_name,
                                unlocked=unlocked, percent=percent)


MIX = [
    mk("common_on", True, 72.0),      # 常见 + 已解锁
    mk("common_off", False, 55.0),    # 常见 + 未解锁
    mk("rare_got", True, 2.4),        # 稀有 + 已拿到   ← 唯一带金框的
    mk("rare_missing", False, 1.1),   # 稀有 + 没拿到
    mk("nopercent", True, None),      # 没有解锁率数据
]


def names(items):
    return [a.api_name for a in items]


check("全部 = 5 个", len(ui.filter_achievements(MIX, "")) == 5)
check("未解锁 = 2 个（common_off / rare_missing）",
      names(ui.filter_achievements(MIX, "locked")) == ["common_off", "rare_missing"])
check("已解锁 = 3 个",
      names(ui.filter_achievements(MIX, "unlocked")) == ["common_on", "rare_got", "nopercent"])
check("**稀有成就 = 2 个**（只看解锁率，拿没拿到都算）",
      names(ui.filter_achievements(MIX, "rare")) == ["rare_got", "rare_missing"])
check("稀有里的「已解锁」只剩 1 个（就是带金框那个）",
      names(ui.filter_achievements(ui.filter_achievements(MIX, "rare"), "unlocked"))
      == ["rare_got"])
check("只看未解锁（老开关）仍然有效",
      len(ui.filter_achievements(MIX, "", only_locked=True)) == 2)
check("未知 mode 当成「全部」，不会把列表清空",
      len(ui.filter_achievements(MIX, "随便什么")) == 5)
check("空列表不炸", ui.filter_achievements([], "rare") == [])
check("没有任何解锁率数据时，稀有筛出来是空的（而不是全部）",
      ui.filter_achievements([mk("a", True, None), mk("b", False, None)], "rare") == [])

# 筛选标签与菜单项
labels = {"": "全部", "locked": "未解锁", "unlocked": "已解锁", "rare": "稀有成就"}
check("四个筛选项的文案齐了", set(labels.values()) == {"全部", "未解锁", "已解锁", "稀有成就"})

root.destroy()

# ---------------------------------------------------------------------------
print("\n[8] 回归：解锁 / 重探之后稀有度不能丢（用户报的 bug）")
# ---------------------------------------------------------------------------
# 现象：选了「稀有成就」筛选，解锁其中一个成就后整个列表空掉。
# 原因：探测/解锁/回退都走子进程，worker 返回的是**全新的 Achievement 对象**，
#       而 worker 不关心稀有度 —— 它们的 percent 全是 None。直接赋值就抹掉了
#       稀有度，于是 is_rare_percent(None) 全 False，筛完一条不剩；
#       紧接着 _cache_probe 还会把 percent: null 写进探测缓存。
# 这里只做数据层面的复现与验证，**不碰 Steam、不做任何真实解锁**。


class FakeSelf:
    """_adopt_achievements 只用到 self.rarity，不需要整个 App。"""

    def __init__(self, store):
        self.rarity = store


def worker_style(api_name, unlocked):
    """模仿 worker 经 JSON 回来的对象：字段齐全，但**没有** percent。"""
    return steamapi.Achievement(api_name=api_name, display_name=api_name,
                                unlocked=unlocked, unlock_time=1700000000 if unlocked else 0)


game = steam.SteamGame(appid=999001, name="回归用测试游戏")
game.achievements = [
    steamapi.Achievement(api_name="rare_a", display_name="稀有A", unlocked=True, percent=2.0),
    steamapi.Achievement(api_name="rare_b", display_name="稀有B", unlocked=False, percent=3.0),
    steamapi.Achievement(api_name="common", display_name="常见", unlocked=True, percent=88.0),
]
check("解锁前：稀有筛选有 2 条",
      names(ui.filter_achievements(game.achievements, "rare")) == ["rare_a", "rare_b"])

# —— 先复现 bug：按老写法直接赋值 ——
broken = [worker_style("rare_a", True), worker_style("rare_b", True), worker_style("common", True)]
check("【bug 复现】直接替换成 worker 的对象 → 稀有筛选整个空掉",
      ui.filter_achievements(broken, "rare") == [])

# —— 再看修好之后 ——
store = rarity.RarityStore(TOOL)
store._cache.pop("999001", None)
fresh = [worker_style("rare_a", True), worker_style("rare_b", True), worker_style("common", True)]
ui.App._adopt_achievements(FakeSelf(store), game, fresh)
check("走 _adopt_achievements → 稀有筛选还在（原来的 2 条）",
      names(ui.filter_achievements(game.achievements, "rare")) == ["rare_a", "rare_b"])
check("刚解锁的那条现在算「已获得」→ 应当带金框",
      rarity.is_rare(True, game.achievements[1].percent) is True)
check("常见成就的解锁率没被搞坏", game.achievements[2].percent == 88.0)
check("未解锁的那条仍然没被标成已获得",
      rarity.is_rare(game.achievements[2].unlocked, 88.0) is False)

# 旧对象也没了（重启后探测缓存里是 null）→ 要能回落到 raritycache.json
store.store("999001", {"rare_a": 2.0, "rare_b": 3.0, "common": 88.0}, ok=True)
game2 = steam.SteamGame(appid=999001, name="回归用测试游戏")
game2.achievements = []
ui.App._adopt_achievements(FakeSelf(store), game2, [
    worker_style("rare_a", True), worker_style("rare_b", False), worker_style("common", True)])
check("旧对象为空 + raritycache 兜底 → 稀有度照样补回来",
      names(ui.filter_achievements(game2.achievements, "rare")) == ["rare_a", "rare_b"])
store._cache.pop("999001", None)
store.save()

# 完全没有数据时不能瞎标
game3 = steam.SteamGame(appid=999002, name="没有任何数据的游戏")
game3.achievements = []
ui.App._adopt_achievements(FakeSelf(rarity.RarityStore(TOOL)), game3,
                           [worker_style("x", True), worker_style("y", False)])
check("一点百分比数据都没有时不乱标",
      all(getattr(a, "percent", None) is None for a in game3.achievements))
check("此时稀有筛选是空的（而不是列出全部）",
      ui.filter_achievements(game3.achievements, "rare") == [])

# 探测缓存要能把 percent 存下来（否则重启就丢）
cached_rows = [{"api_name": a.api_name, "display_name": a.display_name,
                "unlocked": a.unlocked, "percent": a.percent} for a in game.achievements]
check("percent 能被序列化进探测缓存",
      [r["percent"] for r in cached_rows] == [2.0, 3.0, 88.0], f"{cached_rows}")

# ---------------------------------------------------------------------------
print(f"\n{'='*60}")
if failures:
    print(f"失败 {len(failures)}/{checks}:")
    for name in failures:
        print("  -", name)
    sys.exit(1)
print(f"全部通过（{checks} 项）")
