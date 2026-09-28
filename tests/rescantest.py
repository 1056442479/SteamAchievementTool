"""「重新扫描」必须**真的重探全部成就**，不能沿用探测缓存（用户报的问题）。

对照实验：
  1. 先让 App 正常加载（这一步会吃探测缓存，游戏都是 probed 状态）
  2. 点「重新扫描」→ 断言**每一个**非工具游戏都被真的探测了一遍
  3. 再走一次普通扫描（reprobe=False，等价于启动时的行为）→ 断言不会再重探

全程用桩替换 `_probe_one`，**不碰 Steam、不写探测缓存**。
"""

import os
import sys
import time
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import steam, steamapi, ui  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
CHECKS = 0


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


ui.steam.is_steam_running = lambda: True
ui.storedata.is_online = lambda *a, **k: False
for _n in ("showinfo", "showwarning", "showerror"):
    setattr(messagebox, _n, lambda t, m="", **k: "ok")
messagebox.askyesno = lambda *a, **k: False
ui.messagebox = messagebox

app = ui.App(TOOL, scale=1.0)

# 桩：不联网、不扫盘、不写缓存
app._background_name_pass = lambda *a, **k: None
app._background_risk_pass = lambda *a, **k: None
app._prefetch_icons = lambda *a, **k: None
app._ensure_rarity = lambda *a, **k: None
probed_calls = []


def fake_probe_one(game):
    probed_calls.append(game.appid)
    time.sleep(0.01)
    return [steamapi.Achievement(api_name="STUB_A", display_name="桩成就A", unlocked=True),
            steamapi.Achievement(api_name="STUB_B", display_name="桩成就B", unlocked=False)]


app._probe_one = fake_probe_one
app._cache_probe = lambda *a, **k: None
app._prefetch_capsule = lambda *a, **k: None

state = {"phase": 0, "ticks": 0, "cached_probed": []}


def step():
    state["ticks"] += 1
    if state["ticks"] > 400:
        check("在超时前跑完", False, f"停在 phase={state['phase']}")
        app.quit()
        return

    # ---- 阶段 0：等首次加载完成（这一步会吃缓存）----------------------
    if state["phase"] == 0:
        if app._busy or not app.games:
            app.after(300, step)
            return
        cached = [g for g in app.games if g.probed and not g.is_tool]
        state["cached_probed"] = [g.appid for g in cached]
        print(f"       首次加载：共 {len(app.games)} 个条目，"
              f"其中带缓存已探测 {len(cached)} 个")
        check("首次加载确实用上了缓存（否则这个回归没意义）", bool(cached))
        # 让用户「点重新扫描」
        probed_calls.clear()
        app.scan_games(reprobe=True)
        state["phase"] = 1
        app.after(600, step)
        return

    # ---- 阶段 1：等强制重探跑完 ---------------------------------------
    if state["phase"] == 1:
        if app._busy or app._probe_queue or not app.games:
            app.after(300, step)
            return
        non_tool = [g.appid for g in app.games if not g.is_tool]
        print(f"       重新扫描后：实际探测了 {len(probed_calls)} 次，"
              f"非工具游戏共 {len(non_tool)} 个")
        print(f"       状态栏: {app.lbl_status.cget('text')}")
        check("**每个**非工具游戏都被真探测了",
              sorted(probed_calls) == sorted(non_tool),
              f"探了 {len(set(probed_calls))} 个 vs 应探 {len(non_tool)} 个")
        check("带缓存的那批也被重探了（不是只补没探过的）",
              set(state["cached_probed"]) <= set(probed_calls),
              f"缓存里 {len(state['cached_probed'])} 个，重探覆盖 "
              f"{len(set(state['cached_probed']) & set(probed_calls))} 个")
        check("成就数据换成了刚探回来的",
              any(a.api_name == "STUB_A" for g in app.games for a in g.achievements))
        check("收尾文案是「重新探测完成」",
              "重新探测完成" in app.lbl_status.cget("text"),
              app.lbl_status.cget("text"))
        # 进入对照：普通扫描（启动时的行为）不该再重探
        probed_calls.clear()
        app.scan_games()          # reprobe 默认 False
        state["phase"] = 2
        app.after(600, step)
        return

    # ---- 阶段 2：普通扫描不应该重探已探测过的游戏 ----------------------
    if app._busy or app._probe_queue or not app.games:
        app.after(300, step)
        return
    print(f"       普通扫描（reprobe=False）实际探测 {len(probed_calls)} 次")
    check("普通扫描不再重探已有缓存的游戏", len(probed_calls) == 0,
          f"探了 {len(probed_calls)} 次: {probed_calls[:5]}")
    app.after(200, app.quit)


app.after(500, step)
app.mainloop()

print()
print("=" * 72)
if FAILED:
    print(f"重新扫描回归失败 {len(FAILED)}/{CHECKS}:")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print(f"重新扫描回归全部通过（{CHECKS} 项）")
