"""账号显示回归：**没登录时不能显示用户名**（用户报的 bug）。

现象：不管 Steam 有没有登录，界面顶部永远显示上一次用过的账号名（昵称 + 账号名）。

根因：``steam.current_account()`` 只读 ``config/loginusers.vdf`` ——
那是「这台机器**登录过**哪些账号」的**历史记录**，Steam 关着、或者开着停在
登录界面，它照样有内容。所以「有没有登录」这件事根本没人检查。

现在以 Steam 自己维护的 ``HKCU\\Software\\Valve\\Steam\\ActiveProcess\\ActiveUser``
为准（登录后写账号 ID，退到登录界面归 0），并且要求 Steam 进程真的在跑。

只读验证，不改任何东西、不碰 Steam 写接口。
"""

import os
import sys
import time
import tkinter
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import steam, ui  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
CHECKS = 0


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


ROOT = steam.find_steam_root()
print(f"Steam 目录: {ROOT}")

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("1) current_account() 的五种状态")
print("=" * 72)
real_running = steam.is_steam_running
real_uid = steam.active_user_id
try:
    users = steam.login_users(ROOT)
    print(f"       loginusers.vdf 里的历史账号: "
          f"{[(a.persona_name, a.account_name) for a in users.values()]}")
    check("loginusers.vdf 能读到历史账号（这正是 bug 的来源）", bool(users))

    # ① 真实状态
    real = steam.current_account(ROOT)
    print(f"       真实状态: signed_in={real.signed_in} display={real.display!r} "
          f"reason={real.offline_reason!r}")
    if steam.is_steam_running() and steam.active_user_id() > 0:
        check("① Steam 在跑且已登录 → signed_in=True", real.signed_in is True)
        check("① 显示的是真名字", real.persona_name in real.display)
    else:
        print("       （本机当前没登录，跳过 ① 的正向断言）")

    # ② 在跑但停在登录界面
    steam.is_steam_running = lambda: True
    steam.active_user_id = lambda: 0
    a2 = steam.current_account(ROOT)
    print(f"       ② {a2.display!r}  signed_in={a2.signed_in}  account_id={a2.account_id!r}")
    check("② 在跑但没登录 → signed_in=False", a2.signed_in is False)
    check("② 显示「未登录」", a2.display.startswith("未登录"))
    check("② 说明原因", "未选择账号" in a2.display)
    check("② **不显示任何账号名**",
          not any(u.persona_name and u.persona_name in a2.display for u in users.values()))
    check("② 仍然保留 account_id（存档/时长还要用）", bool(a2.account_id))

    # ③ 登录的账号不在 loginusers 里
    steam.active_user_id = lambda: 999999999
    a3 = steam.current_account(ROOT)
    check("③ 未知账号也算已登录", a3.signed_in is True)
    check("③ 退化成显示 SteamID64（不显示别人的名字）",
          a3.display == "76561198960265727", a3.display)

    # ④ Steam 没在跑（ActiveUser 可能是上次留下的脏值）
    steam.is_steam_running = lambda: False
    steam.active_user_id = real_uid
    a4 = steam.current_account(ROOT)
    print(f"       ④ {a4.display!r}  signed_in={a4.signed_in}")
    check("④ Steam 未运行 → signed_in=False", a4.signed_in is False)
    check("④ 显示「Steam 未运行」", "Steam 未运行" in a4.display)
    check("④ 同样不显示账号名",
          not any(u.persona_name and u.persona_name in a4.display for u in users.values()))
    check("④ account_id 仍可用（离线也能看存档）", a4.account_id == a2.account_id)
finally:
    steam.is_steam_running = real_running
    steam.active_user_id = real_uid

check("⑤ 恢复真实状态", steam.current_account(ROOT).display == real.display)

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("2) 界面：没登录时顶部不能出现用户名")
print("=" * 72)

# ⚠ 必须用 mainloop + after 驱动（App 的 worker 回调走 root.after，
#   主线程 update() 空转时跨线程 after 会被丢掉）。
steam.active_user_id = lambda: 0          # 假装「Steam 在跑但没人登录」
ui.steam.is_steam_running = lambda: True
for _n in ("showinfo", "showwarning", "showerror"):
    setattr(messagebox, _n, lambda t, m="", **k: "ok")
messagebox.askyesno = lambda *a, **k: False
ui.messagebox = messagebox

app = ui.App(TOOL, scale=1.0)
state = {"phase": 0, "ticks": 0}
names = [a.persona_name for a in steam.login_users(ROOT).values() if a.persona_name]
real_signed_in = real.signed_in


def step():
    state["ticks"] += 1
    if state["ticks"] > 300:
        check("看门狗在超时前完成", False, f"停在 phase={state['phase']}")
        app.quit()
        return

    # -- 阶段 0：确认「在跑但没登录」时标签正确 -------------------------
    if state["phase"] == 0:
        if not app.account.steamid64:
            app.after(200, step)
            return
        label = app.lbl_account.cget("text")
        title = app.title()
        print(f"       顶部标签: {label!r}")
        print(f"       窗口标题: {title!r}")
        check("界面标签说「未登录」", "未登录" in label)
        check("界面标签里没有任何账号名",
              not any(n in label for n in names), f"账号名={names}")
        check("界面标签里没有 SteamID64 数字", not any(c.isdigit() for c in label), label)
        check("窗口标题里没有账号名", not any(n in title for n in names))
        check("app.account.signed_in 为 False", app.account.signed_in is False)
        # 进入下一阶段：把「当前登录账号」恢复成真的，什么都不点，
        # 看门狗应该自己把标签改回来（3 秒一次）
        steam.active_user_id = real_uid
        state["phase"] = 1
        app.after(600, step)
        return

    # -- 阶段 1：看门狗把状态从「未登录」自动翻成「已登录」 -------------
    if state["phase"] == 1:
        label = app.lbl_account.cget("text")
        if real_signed_in and "未登录" in label and state["ticks"] < 60:
            app.after(400, step)          # 等看门狗那一跳
            return
        if not real_signed_in:
            print("       （当前本来就没登录，跳过「自动翻成已登录」）")
            ui.steam.is_steam_running = lambda: False      # 模拟 Steam 被关掉
            state["phase"] = 2
            app.after(300, step)
            return
        print(f"       恢复登录后自动变成: {label!r}（没有手动重扫）")
        check("看门狗自动把标签改回账号名", real.persona_name in label, label)
        check("此时 signed_in 为 True", app.account.signed_in is True)
        # 进入下一阶段：模拟 Steam 被关掉
        ui.steam.is_steam_running = lambda: False
        state["phase"] = 2
        app.after(600, step)
        return

    # -- 阶段 2：Steam 关掉后，标签要自己变成「未运行」 -----------------
    label = app.lbl_account.cget("text")
    if "Steam 未运行" not in label and state["ticks"] < 120:
        app.after(400, step)
        return
    print(f"       Steam 关掉后自动变成: {label!r}（同样没有手动重扫）")
    check("看门狗把标签改成「Steam 未运行」", "Steam 未运行" in label, label)
    check("关掉后不显示账号名", not any(n in label for n in names), label)
    app.after(200, app.quit)


app.after(400, step)
app.mainloop()
steam.active_user_id = real_uid
ui.steam.is_steam_running = real_running

# ---------------------------------------------------------------------------
print()
print("=" * 72)
if FAILED:
    print(f"账号显示回归失败 {len(FAILED)}/{CHECKS}:")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print(f"账号显示回归全部通过（{CHECKS} 项）")
