"""性能回归：热点路径微基准 + 预算断言。

和 ``tools/perftest.py`` 的分工：

* ``tools/perftest.py`` —— 起真实 App，量「切游戏 / 滚动」的端到端耗时（慢，要看真人环境）
* **本文件** —— 不起 App，直接量各热点函数，并给出**预算**；超预算就失败，
  适合当回归绊线（毫秒级跑完）

覆盖：图标管线、金色光晕、虚拟列表重绘、筛选、排序、稀有度映射、缓存落盘、
冷启动 import、内存增长。
"""

import ctypes
import gc
import glob
import os
import sys
import time
import tkinter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import gdiimage, icons, rarity, ui  # noqa: E402
from sat import steam, steamapi  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
CHECKS = 0
_rows = []


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


def report(label, ms, budget_ms, note=""):
    """记一行耗时并断言预算。"""
    status = "PASS" if ms <= budget_ms else "FAIL"
    print(f"[{status}] {label:<44} {ms:8.2f} ms  (预算 {budget_ms} ms) {note}")
    global CHECKS
    CHECKS += 1
    if ms > budget_ms:
        FAILED.append(label)
    _rows.append((label, ms, budget_ms))
    return ms


def rss_kb():
    """当前进程常驻内存（KB）。"""
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]
    info = Counters()
    info.cb = ctypes.sizeof(Counters)
    ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(info), info.cb)
    return info.WorkingSetSize / 1024.0


print("=" * 78)
print("1) 图标管线（每个成就行都要走一次）")
print("=" * 78)
ICONS = sorted(p for p in glob.glob(os.path.join(TOOL, "iconcache", "*", "*.png"))
               if os.path.basename(p) != "capsule.png")
print(f"样本：{len(ICONS)} 张本地图标")
root = tkinter.Tk()
root.withdraw()

if ICONS:
    sample = ICONS[:min(40, len(ICONS))]

    def t_render():
        for p in sample:
            gdiimage.render_png(path=p, size=(44, 44), fit="contain",
                                background=(20, 26, 34))

    start = time.perf_counter()
    t_render()
    render_ms = (time.perf_counter() - start) * 1000 / len(sample)
    report("GDI+ 解码+缩放+编码 (44px)", render_ms, 6.0)

    pngs = [gdiimage.render_png(path=p, size=(44, 44), fit="contain") for p in sample]
    import base64
    b64 = [base64.b64encode(x).decode("ascii") for x in pngs]
    start = time.perf_counter()
    held = [tkinter.PhotoImage(data=s, master=root) for s in b64]
    photo_ms = (time.perf_counter() - start) * 1000 / len(sample)
    report("tk PhotoImage 构造", photo_ms, 3.0)
    del held

    cache = gdiimage.PhotoCache(tkinter)
    for p in sample:
        cache.get(("k", p), path=p, size=(44, 44))
    start = time.perf_counter()
    for _ in range(20):
        for p in sample:
            cache.get(("k", p), path=p, size=(44, 44))
    hit_ms = (time.perf_counter() - start) * 1000 / (20 * len(sample))
    report("缓存命中（dict 查找）", hit_ms, 0.05)
else:
    print("（没有本地图标样本，跳过）")

start = time.perf_counter()
glow = gdiimage.render_glow_png(box=(62, 62), spread=9)
glow_ms = (time.perf_counter() - start) * 1000
report("金色光晕渲染（每次启动只做一次）", glow_ms, 30.0, f"{len(glow)} B")
photo_cache = gdiimage.PhotoCache(tkinter)
photo_cache.glow((62, 62), 9, rarity.GOLD_GLOW, rarity.GOLD_CORE)
start = time.perf_counter()
for _ in range(100):
    photo_cache.glow((62, 62), 9, rarity.GOLD_GLOW, rarity.GOLD_CORE)
reuse_ms = (time.perf_counter() - start) * 1000 / 100
report("光晕复用（稀有行都吃这个）", reuse_ms, 0.05)

# ---------------------------------------------------------------------------
print()
print("=" * 78)
print("2) 虚拟列表重绘（滚动时每帧都跑）")
print("=" * 78)


class FakeApp:
    def __init__(self, photos):
        self.photos = photos
        self.rare_spread = 9
        self.f_body = ("Microsoft YaHei UI", 10)
        self.f_row = ("Microsoft YaHei UI", 10, "bold")
        self.f_tiny = ("Microsoft YaHei UI", 9)

    def px(self, v):
        return int(round(v))


holder = tkinter.Frame(root, bg=ui.C["panel"], width=1000, height=700)
holder.pack(fill="both", expand=True)
holder.pack_propagate(False)
app = FakeApp(photo_cache)
canvas = ui.AchievementList(holder, app)
canvas.pack(fill="both", expand=True)
# 必须让窗口真正映射出几何尺寸，否则 winfo_height() 还是 1，
# 虚拟列表只会画两三行，重绘耗时就没意义了。
root.deiconify()
root.geometry("1000x700")
for _ in range(5):
    root.update_idletasks()
    root.update()
print(f"       画布尺寸 {canvas.winfo_width()}x{canvas.winfo_height()} px"
      f"，行高 {canvas.row_h}，一屏可见约 "
      f"{canvas.winfo_height() // max(1, canvas.step())} 行")

icon_path = ICONS[0] if ICONS else ""


def make_rows(count, rare_every=5):
    out = []
    for i in range(count):
        unlocked = i % 3 != 0
        if i % rare_every == 0:
            pct = 2.0 + (i % 5)
        else:
            pct = 40.0 + (i % 50)
        out.append(steamapi.Achievement(api_name=f"A{i}", display_name=f"成就 {i}",
                                        description="描述文本，用来量文字排版开销",
                                        unlocked=unlocked, icon_path=icon_path,
                                        percent=pct, unlock_time=1700000000))
    return out


for count in (50, 500, 5000):
    items = make_rows(count)
    canvas.set_items(items)
    root.update()
    start = time.perf_counter()
    for _ in range(10):
        canvas.redraw()
    ms = (time.perf_counter() - start) * 1000 / 10
    seen = canvas.visible_range()
    report(f"整屏重绘（共 {count} 行，实画 {seen[1] - seen[0]} 行）", ms, 40.0)
    check(f"{count} 行时只画可见的那十几行", seen[1] - seen[0] < 40, str(seen))

# 滚动一屏 20 次
items = make_rows(5000)
canvas.set_items(items)
root.update()
start = time.perf_counter()
for _ in range(20):
    canvas.yview_scroll(3, "units")
    root.update()
scroll_ms = (time.perf_counter() - start) * 1000 / 20
report("滚动一帧（含 yview + 重绘）", scroll_ms, 45.0)

# ---------------------------------------------------------------------------
print()
print("=" * 78)
print("3) 过滤 / 排序 / 稀有度映射（列表越长越明显）")
print("=" * 78)
big = make_rows(5000, rare_every=7)
for mode in ("", "locked", "unlocked", "rare"):
    start = time.perf_counter()
    for _ in range(10):
        ui.filter_achievements(big, mode)
    ms = (time.perf_counter() - start) * 1000 / 10
    got = len(ui.filter_achievements(big, mode))
    report(f"筛选 mode={mode or 'all'!r}（5000 条 → {got} 条）", ms, 15.0)

games = [steam.SteamGame(appid=i, name=f"Game {i:x}",
                         playtime_minutes=(i * 37) % 6000,
                         last_played=1600000000 + i * 111)
         for i in range(2000)]
for g in games:
    # total / acquired / perfect 都是按 achievements 算出来的属性，不能直接赋值
    total = 10 + (g.appid % 90)
    got = total // 2
    g.achievements = [steamapi.Achievement(api_name=f"a{k}", unlocked=k < got)
                      for k in range(total)]
    g.probed = True
check("测试数据：total/acquired 由 achievements 推出",
      games[0].total == 10 + (games[0].appid % 90), f"{games[0].total}")
start = time.perf_counter()
for _ in range(5):
    ui.sort_games(games)
sort_ms = (time.perf_counter() - start) * 1000 / 5
report("游戏列表排序（2000 个游戏）", sort_ms, 60.0)

pct_map = {f"A{i}": float(i % 100) for i in range(5000)}
store = rarity.RarityStore(TOOL)
store.store(999999, pct_map, ok=True)
start = time.perf_counter()
for _ in range(10):
    store.cached(999999)
cached_ms = (time.perf_counter() - start) * 1000 / 10
report("稀有度映射读取（5000 条）", cached_ms, 20.0)
store._cache.pop("999999", None)
store.save()

start = time.perf_counter()
for i in range(20000):
    steamapi.Achievement(api_name=f"X{i}", display_name="n", unlocked=True, percent=3.0)
build_ms = (time.perf_counter() - start) * 1000 / 20000
report("Achievement 对象构造（每个成就建一次）", build_ms, 0.05)

# ---------------------------------------------------------------------------
print()
print("=" * 78)
print("4) 图标并发补齐（网络是慢变量，这里只量调度开销）")
print("=" * 78)
store = icons.IconStore(TOOL)
NAMES = [f"hash{i}" for i in range(60)]


def stubbed(sleep=0.01):
    def fake_fetch(appid, name):
        time.sleep(sleep)
        return os.path.join(TOOL, "iconcache", name + ".png")
    store.fetch = fake_fetch


stubbed()
start = time.perf_counter()
store.fetch_many(1, NAMES, workers=1)
serial = time.perf_counter() - start
stubbed()
start = time.perf_counter()
store.fetch_many(1, NAMES, workers=6)
conc = time.perf_counter() - start
print(f"       60 张：串行 {serial:.2f}s → 6 并发 {conc:.2f}s（{serial / max(conc, 1e-9):.1f}x）")
check("并发确实更快（>=3x）", serial / max(conc, 1e-9) >= 3.0,
      f"{serial:.2f}s vs {conc:.2f}s")
start = time.perf_counter()
store.fetch_many(1, [])
report("空列表直接返回", (time.perf_counter() - start) * 1000, 1.0)

# ---------------------------------------------------------------------------
print()
print("=" * 78)
print("5) 冷启动 import 与内存")
print("=" * 78)
import subprocess
start = time.perf_counter()
proc = subprocess.run(
    [sys.executable, "-c",
     "import time;t=time.perf_counter();import sat.ui;print('%.0f'%((time.perf_counter()-t)*1000))"],
    cwd=TOOL, capture_output=True, text=True, timeout=120)
import_ms = float((proc.stdout or "0").strip() or 0)
report("冷启动 import sat.ui（不含建窗口）", import_ms, 3000.0, proc.stderr.strip()[:60])

gc.collect()
# 注意：Windows 工作集是按页统计的，样本太小会量到 0 —— 所以用大一点的批量，
# 并且先把 PNG 也一起持有，保证内存真的被 touch 过。
BATCH = ICONS[:min(300, len(ICONS))] if ICONS else []
pre_pngs = [gdiimage.render_png(path=p, size=(44, 44)) for p in BATCH]
del pre_pngs
gc.collect()
before = rss_kb()
extra = [tkinter.PhotoImage(data=base64.b64encode(gdiimage.render_png(path=p, size=(44, 44)))
                            .decode("ascii"), master=root) for p in BATCH]
for i in range(0, len(extra), 8):        # 触碰一遍，确保页驻留
    extra[i].width()
gc.collect()
after = rss_kb()
delta = after - before
per_icon = delta / max(1, len(extra))
print(f"       {len(extra)} 张 44px PhotoImage 让工作集增加 {delta:.0f} KB"
      f"（{per_icon:.2f} KB/张）")
if delta <= 0:
    print("       （工作集没动：Tk 的位图可能没被算进本进程，这里只作参考）")
check("单张图标内存开销合理（< 40 KB）", per_icon < 40, f"{per_icon:.2f} KB")
del extra
gc.collect()

canvas.set_items(make_rows(200, rare_every=3))
root.update()
print(f"       画布元素数（200 行数据、只画可见屏）：{len(canvas.find_all())}")
check("画布元素数量与总行数无关（虚拟列表没退化）",
      len(canvas.find_all()) < 400, str(len(canvas.find_all())))

root.destroy()

# ---------------------------------------------------------------------------
print()
print("=" * 78)
if _rows:
    print("耗时汇总（ms）：")
    for label, ms, budget in _rows:
        print(f"   {label:<44} {ms:8.3f}  / 预算 {budget}")
print()
if FAILED:
    print(f"性能回归失败 {len(FAILED)}/{CHECKS}:")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print(f"性能回归全部通过（{CHECKS} 项）")
