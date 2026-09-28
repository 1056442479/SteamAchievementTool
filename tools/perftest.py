"""量一下切换游戏的耗时（切换卡顿的量化依据）。

⚠ **必须跑在 `mainloop()` 里，不能用 `update()` 空转等。**

这不是风格问题，是 tkinter 的硬约束：App 内部所有「worker 线程 → 主线程」的回调用的是
`root.after(0, fn)`，而**从非主线程调 `after()` 只在主线程真正处于 mainloop 时才成立**。
一旦改成在主线程里 `while ...: app.update()` 空转，Tcl 会判定
`RuntimeError: main thread is not in main loop`，每次投递都被 `_post()` 吞掉 ——
表现就是扫描永远停在 0 个游戏（老版本还会无限循环，实测卡了 18 分钟）。

所以这里和 `tools/screenshot.py` 一样，用 `after()` 驱动的状态机。

另外两个无人值守的保命措施：
* 把所有模态对话框改成「打印 + 直接返回」，否则网络抽风弹一个 `askretrycancel` 就永久阻塞；
* 总超时，超了就打诊断信息退出，绝不无限等。
"""

import os
import sys
import time
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import ui  # noqa: E402

TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 1145350
DEADLINE_SECONDS = 240

ui.steam.is_steam_running = lambda: True          # 别弹「Steam 没启动」

for _name in ("showinfo", "showwarning", "showerror"):
    setattr(messagebox, _name,
            (lambda kind: lambda title, message="", **kw: print(
                f"[{kind}] {title}: {str(message)[:120]}", flush=True))(_name))
messagebox.askyesno = lambda title, message="", **kw: (
    print(f"[askyesno] {title}", flush=True), False)[1]
messagebox.askretrycancel = lambda title, message="", **kw: (
    print(f"[askretrycancel] {title} → 当作取消", flush=True), False)[1]
ui.messagebox = messagebox

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = ui.App(TOOL, scale=1.0)
started = time.time()
state = {"phase": "wait", "targets": [], "index": 0}


def deadline_hit():
    return time.time() - started > DEADLINE_SECONDS


def bail(reason):
    print(f"放弃：{reason}（已用 {time.time() - started:.0f}s）", flush=True)
    app.after(100, app.quit)


def step():
    if deadline_hit():
        bail(f"总超时，games={len(app.games)} busy={app._busy} "
             f"status={app.lbl_status.cget('text')!r}")
        return

    # -- 1) 等扫描就绪 ----------------------------------------------------
    if state["phase"] == "wait":
        if app._busy or not app.games:
            app.after(300, step)
            return
        print(f"扫描就绪，用时 {time.time() - started:.1f}s，共 {len(app.games)} 个游戏",
              flush=True)
        targets = [g for g in app.games if g.probed and g.total >= 40][:3]
        if not targets:
            pick = next((g for g in app.games
                         if g.total >= 40 or g.appid == TARGET), app.games[0])
            print("先探测一个游戏用于计时:", pick.name, flush=True)
            app.current = pick
            app.probe_game(pick, silent=True)
            state["phase"] = "probing"
            app.after(500, step)
            return
        state["targets"] = targets
        state["phase"] = "measure"
        app.after(300, step)
        return

    # -- 2) 等手动探测完成 ------------------------------------------------
    if state["phase"] == "probing":
        if app._busy:
            app.after(400, step)
            return
        targets = [g for g in app.games if g.probed and g.total >= 40][:3]
        if not targets:
            bail("探测完还是没有可用于计时的游戏")
            return
        state["targets"] = targets
        state["phase"] = "measure"
        app.after(300, step)
        return

    # -- 3) 计时 ----------------------------------------------------------
    if state["phase"] == "measure":
        print("参与测试的游戏:", [(g.display_name, g.total) for g in state["targets"]],
              flush=True)
        for game in state["targets"]:
            app.tree.selection_set(str(game.appid))
            begin = time.perf_counter()
            app._on_select_game()
            first = time.perf_counter() - begin
            app.update_idletasks()
            print(f"{game.display_name:<28} 首次渲染 {first * 1000:6.1f} ms "
                  f"（{len(app.rows)} 行，画布 {len(app.canvas.find_all())} 个元素）",
                  flush=True)
            begin = time.perf_counter()
            app._on_select_game()                     # 再点一次同一个游戏
            print(f"{'':<28} 重复点击 {(time.perf_counter() - begin) * 1000:6.1f} ms",
                  flush=True)

        game = state["targets"][0]
        app.tree.selection_set(str(game.appid))
        app._on_select_game()
        app.update_idletasks()
        begin = time.perf_counter()
        for _ in range(20):
            app.canvas.yview_scroll(3, "units")
        print(f"滚动一帧 {(time.perf_counter() - begin) / 20 * 1000:.1f} ms（20 次平均）",
              flush=True)

        # 换游戏时「缓存命中」的路径也量一下（第二次点同一个游戏走缓存）
        begin = time.perf_counter()
        for _ in range(5):
            app._on_select_game()
        print(f"重复切换一帧 {(time.perf_counter() - begin) / 5 * 1000:.1f} ms",
              flush=True)
        state["phase"] = "done"
        app.after(200, app.quit)
        return


app.after(500, step)
app.mainloop()
print(f"总用时 {time.time() - started:.1f}s", flush=True)
