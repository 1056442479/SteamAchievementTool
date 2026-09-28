"""Steam 一键成就工具 —— 入口。

用法::

    python main.py                  启动图形界面
    python main.py --list           命令行列出已安装游戏与风险判定
    python main.py --probe 1627720  命令行探测指定游戏的成就
    python main.py --selfcheck      环境自检
"""

from __future__ import annotations

import argparse
import os
import sys

# 路径分两种，单文件 exe 打包后必须区分开：
#   TOOL_ROOT     —— 可写数据（config.json / probe_cache.json / runtime / iconcache / backups）
#                    源码运行时 = 脚本目录；exe 运行时 = **exe 所在目录**（否则写进临时解包目录，
#                    退出就被删，于是每次启动都「找不到 steam_api64.dll」）
#   RESOURCE_ROOT —— 随程序分发的只读资源（assets 图标），exe 里在 _MEIPASS 解包目录
if getattr(sys, "frozen", False):
    TOOL_ROOT = os.path.dirname(os.path.abspath(sys.executable))
    RESOURCE_ROOT = getattr(sys, "_MEIPASS", TOOL_ROOT)
else:
    TOOL_ROOT = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_ROOT = TOOL_ROOT
for _path in (TOOL_ROOT, RESOURCE_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# Windows 控制台默认可能是 GBK，统一按 UTF-8 输出，避免中文乱码
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sat import gdiimage, risk, steam, steamapi  # noqa: E402
from sat.store import Store  # noqa: E402


def cmd_selfcheck() -> int:
    print("=" * 68)
    print("Steam 一键成就工具 · 环境自检")
    print("=" * 68)
    ok = True

    root = steam.find_steam_root()
    print(f"[{'OK ' if root else 'FAIL'}] Steam 目录        : {root or '未找到'}")
    ok &= bool(root)
    if not root:
        return 1

    libraries = steam.library_folders(root)
    print(f"[OK ] 游戏库数量        : {len(libraries)}")
    for lib in libraries:
        print(f"        · {lib}")

    account = steam.current_account(root)
    # 只有真登录了才算 OK。loginusers.vdf 是历史记录，Steam 关着也有名字，
    # 不能拿它当「账号可用」的证据 —— 那样没登录也会报 OK。
    if account.signed_in:
        print(f"[OK ] Steam 账号        : {account.display} / {account.steamid64}")
    else:
        print(f"[WARN] Steam 账号        : {account.display}"
              f"（成就读写要等 Steam 登录后才能用）")
    # 没登录不算 FAIL：游戏列表、存档管理、风险判定这些不需要账号就能用。
    # 真正要账号的是成就读写，那一步自己会拦住。

    games = steam.installed_games(libraries, include_tools=False)
    print(f"[{'OK ' if games else 'FAIL'}] 已安装游戏        : {len(games)} 个")
    ok &= bool(games)

    dlls = steam.find_steam_api_dll(libraries)
    print(f"[{'OK ' if dlls else 'FAIL'}] steam_api64.dll   : 找到 {len(dlls)} 份")
    if dlls:
        print(f"        首选: {dlls[0]}")
    ok &= bool(dlls)

    print(f"[{'OK ' if gdiimage.gdiplus_available() else 'FAIL'}] GDI+ 图像管线      : "
          f"{'可用' if gdiimage.gdiplus_available() else '不可用'}")
    ok &= gdiimage.gdiplus_available()

    cache = steam.HttpCache(root)
    print(f"[{'OK ' if cache.available else '-- '}] HTTP 缓存          : "
          f"{'可用' if cache.available else '不可用'}")
    icons = len(cache.cached_achievement_icons(0)) if cache.available else 0

    try:
        import tkinter

        tk = tkinter.Tk()
        tk.withdraw()
        print(f"[OK ] tkinter          : {tkinter.TkVersion}")
        tk.destroy()
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] tkinter          : {exc}")
        ok = False

    print("=" * 68)
    print("结论:", "环境正常" if ok else "存在问题，请检查上面标记为 FAIL 的项")
    return 0 if ok else 1


def cmd_list() -> int:
    root = steam.find_steam_root()
    if not root:
        print("未找到 Steam 安装目录")
        return 1
    libraries = steam.library_folders(root)
    games = steam.installed_games(libraries, include_tools=True)
    store = Store(TOOL_ROOT)
    print(f"Steam: {root}   账号: {steam.current_account(root).display}")
    print(f"共 {len(games)} 个条目\n")
    header = f"{'AppID':>9}  {'游戏':<34} {'成就':>9}  {'完美':<5} {'风险':<8} VAC"
    print(header)
    print("-" * len(header))
    for game in games:
        cached = store.get_probe(game.appid)
        if cached:
            items = cached.get("achievements", [])
            total = len(items)
            got = sum(1 for a in items if a.get("unlocked"))
            ach = f"{got}/{total}"
            perfect = "是" if total and got == total else "否"
        else:
            ach, perfect = "未探测", "?"
        report = risk.analyze(game.appid, game.name, game.install_path, scan_files=bool(game.install_path))
        name = game.name if len(game.name) <= 32 else game.name[:31] + "…"
        print(f"{game.appid:>9}  {name:<34} {ach:>9}  {perfect:<5} {report.label:<8} "
              f"{'是' if report.vac_protected else '否'}")
        if report.anti_cheat:
            print(f"{'':>9}  └─ 反作弊: {', '.join(report.anti_cheat)}")
        if report.server_side:
            print(f"{'':>9}  └─ 服务端校验成就")
    return 0


def cmd_probe(appid: int, unlock: bool, names, rollback: bool = False,
              language: str = "") -> int:
    root = steam.find_steam_root()
    if not root:
        print("未找到 Steam 安装目录")
        return 1
    if not language:
        # 和 GUI 保持一致：成就文本固定简体中文，不再跟随客户端语言
        language = "schinese"
    client = steamapi.ProbeClient(TOOL_ROOT, os.path.join(TOOL_ROOT, "runtime"),
                                  steam_root=root, language=language)

    dlls = steam.find_steam_api_dll(steam.library_folders(root))
    for path in dlls:
        ok, detail = steamapi.validate_dll(path)
        if ok:
            client.set_dll(path)
            print(f"使用 {path}（{detail}）")
            break
    if not client.available:
        print("未找到可用的 steam_api64.dll")
        return 1

    print(f"正在探测 appid={appid}（独立子进程，语言={language}）…")
    data = client.probe(appid)
    items = data["achievements"]
    print(f"stats_ready={data['stats_ready']}  steamid={data['steamid']}  "
          f"客户端语言={data['language']}  本地schema={'有' if data['schema_used'] else '无'}")
    print(f"共 {len(items)} 个成就")
    for item in items:
        mark = "✔" if item.unlocked else "✘"
        icon = "◉" if item.icon_path else "○"
        print(f"  {mark} {icon} {item.api_name:<34} {item.title}")
        if item.description:
            print(f"          {item.description}")
    got = sum(1 for i in items if i.unlocked)
    print(f"进度: {got}/{len(items)}")

    if rollback:
        targets = names or [i.api_name for i in items if i.unlocked]
        if not targets:
            print("没有可回退的成就")
            return 0
        print(f"\n即将回退 {len(targets)} 个成就: {targets[:8]}{'…' if len(targets) > 8 else ''}")
        outcome = client.lock(appid, targets)
        result = outcome["unlock"]
        print(f"成功 {len(result['ok'])}，失败 {len(result['failed'])}，提交={result['stored']}")
        final = outcome["achievements"]
        print(f"回退后进度: {sum(1 for i in final if i.unlocked)}/{len(final)}")
    elif unlock:
        targets = names or [i.api_name for i in items if not i.unlocked]
        if not targets:
            print("没有需要解锁的成就")
            return 0
        print(f"\n即将解锁 {len(targets)} 个成就: {targets[:8]}{'…' if len(targets) > 8 else ''}")
        outcome = client.unlock(appid, targets)
        result = outcome["unlock"]
        print(f"成功 {len(result['ok'])}，失败 {len(result['failed'])}，提交={result['stored']}")
        final = outcome["achievements"]
        print(f"解锁后进度: {sum(1 for i in final if i.unlocked)}/{len(final)}")
    return 0


def _setup_tcl_env() -> None:
    """让 tkinter 找得到 Tcl/Tk 的脚本库（绿色版 / 精简 Python 必须做这一步）。

    官方安装版靠相对布局能找到 ``tcl\\tcl8.6``；绿色版把 Python 挪了位置后
    ``_tkinter`` 会报 ``Can't find a usable init.tcl``。这里显式设置
    TCL_LIBRARY / TK_LIBRARY 指向本解释器自带的 tcl 目录（找不到就不设）。
    """
    base = getattr(sys, "base_prefix", sys.prefix)
    for version in ("tcl8.6", "tcl8.7", "tcl9.0", "tcl8.5"):
        for parent in ("tcl", "lib", "libs", "Library/lib"):
            tcl_dir = os.path.join(base, *parent.split("/"), version)
            if os.path.isfile(os.path.join(tcl_dir, "init.tcl")):
                os.environ.setdefault("TCL_LIBRARY", tcl_dir)
                tk_dir = os.path.join(os.path.dirname(tcl_dir),
                                      version.replace("tcl", "tk"))
                if os.path.isfile(os.path.join(tk_dir, "tk.tcl")):
                    os.environ.setdefault("TK_LIBRARY", tk_dir)
                return


_setup_tcl_env()


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # 打包成单文件 exe 后，探针子进程只能「把自己再跑一次」，用这个开关区分身份：
    # 一旦出现它就整段转交给 probe_worker（GUI 一点都不碰）。
    if "--probe-worker" in raw:
        raw.remove("--probe-worker")
        from sat import probe_worker
        return probe_worker.main(raw)

    parser = argparse.ArgumentParser(description="Steam 一键成就工具")
    parser.add_argument("--list", action="store_true", help="列出已安装游戏与风险判定")
    parser.add_argument("--probe", type=int, metavar="APPID", help="探测指定游戏的成就")
    parser.add_argument("--unlock", action="store_true", help="与 --probe 搭配：真的执行解锁")
    parser.add_argument("--rollback", action="store_true",
                        help="与 --probe 搭配：回退（撤销）已解锁的成就")
    parser.add_argument("--only", nargs="*", default=None, help="与 --unlock/--rollback 搭配：只处理这些 API 名称")
    parser.add_argument("--lang", default="", help="成就文本语言，如 schinese / english")
    parser.add_argument("--selfcheck", action="store_true", help="环境自检")
    args = parser.parse_args(raw)

    if args.selfcheck:
        return cmd_selfcheck()
    if args.list:
        return cmd_list()
    if args.probe:
        return cmd_probe(args.probe, args.unlock, args.only,
                         rollback=args.rollback, language=args.lang)

    from sat import ui

    return ui.run(TOOL_ROOT, RESOURCE_ROOT)


if __name__ == "__main__":
    sys.exit(main())
