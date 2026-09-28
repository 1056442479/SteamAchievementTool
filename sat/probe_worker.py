"""独立进程成就探测/解锁 worker。

**为什么必须是独立进程**
    steam_api 会把首次 ``SteamAPI_InitFlat`` 时读到的 appid 锁死在进程内。
    之后再改写 ``steam_appid.txt`` 并 ``SteamAPI_Shutdown`` → 重新 Init，
    拿到的仍然是第一个 appid 的统计与成就（实测：同进程连续切换 5 个 appid，
    全部返回第一个游戏的成就列表）。因此每探测一个游戏都必须开一个新进程。

**数据来源与合并策略**
    * 解锁状态 / 解锁时间 / 图标句柄 —— 只能来自 Steamworks API。
    * 成就名称、描述、隐藏标记、Steam 显示顺序、图标文件名 ——
      优先取自本地 schema（``appcache/stats/UserGameStatsSchema_<appid>.bin``），
      它带**多语言**文本，因此可以显示中文；API 返回的文本作为兜底。
    * 图标：先用 schema 的哈希去 Steam 的 HTTP 缓存里找本地文件；
      找不到时用 ``GetAchievementIcon`` 的句柄取 RGBA 并导出成 PNG。

用法（由 sat/steamapi.py 的 ProbeClient 调用）::

    python -m sat.probe_worker --appid 1145350 --dll <steam_api64.dll> \
        --runtime <工作目录> --steam-root <Steam 根目录> --lang schinese \
        [--icon-cache <目录>] [--unlock API名 ...]

输出约定：stdout 最后一行以 ``@@RESULT@@`` 开头，后接 JSON。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import gdiimage, schema, steam, steamapi  # noqa: E402

RESULT_MARK = steamapi.RESULT_MARK

_SAFE = re.compile(r"[^A-Za-z0-9_.\-]+")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Steam 成就探测 worker（独立进程）")
    parser.add_argument("--appid", type=int, required=True)
    parser.add_argument("--dll", required=True, help="steam_api64.dll 的完整路径")
    parser.add_argument("--runtime", required=True, help="存放 steam_appid.txt 的工作目录")
    parser.add_argument("--steam-root", default="", help="Steam 安装根目录（用于读本地 schema）")
    parser.add_argument("--lang", default="", help="优先使用的语言，例如 schinese")
    parser.add_argument("--icon-cache", default="", help="导出图标 PNG 的目录")
    parser.add_argument("--unlock", nargs="*", default=None, help="要解锁的成就 API 名称")
    parser.add_argument("--lock", nargs="*", default=None, help="要撤销解锁的成就 API 名称")
    parser.add_argument("--timeout", type=float, default=8.0, help="等待 stats 就绪的秒数")
    parser.add_argument("--no-icons", action="store_true")
    return parser


def emit(payload: dict) -> None:
    sys.stdout.write("\n" + RESULT_MARK + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------
# 合并 schema 与 API 数据
# --------------------------------------------------------------------------


def merge(
    api_items,
    schema_items,
    language: str,
    cache: "steam.HttpCache | None",
    appid: int,
    icon_cache: str = "",
) -> list:
    """把 schema 的本地化文本 / 图标路径合并进 API 读到的成就列表。

    顺序以 schema 为准（这正是 Steam 客户端的显示顺序）；schema 里没有的
    成就按 API 顺序追加在后面。
    """
    by_name = {item.api_name: item for item in api_items}
    ordered = []
    used = set()

    for entry in schema_items:
        item = by_name.get(entry.api_name)
        if item is None:
            continue
        used.add(entry.api_name)
        ordered.append((item, entry))
    for item in api_items:
        if item.api_name not in used:
            ordered.append((item, None))

    merged = []
    for item, entry in ordered:
        name = item.display_name
        desc = item.description
        hidden = item.hidden
        icon_path = ""

        if entry is not None:
            localized = entry.name_for(language)
            if localized:
                name = localized
            localized_desc = entry.description_for(language)
            if localized_desc:
                desc = localized_desc
            hidden = entry.hidden
            icon_name = entry.icon or ""
            if cache is not None and icon_name:
                icon_path = cache.icon_path(appid, icon_name)
            if not icon_path and icon_name and icon_cache:
                # 我们自己去 CDN 下过的那份（由 GUI 后台任务补）
                stem = os.path.splitext(icon_name)[0]
                own = os.path.join(icon_cache, str(appid), f"{stem}.png")
                if os.path.isfile(own):
                    icon_path = own

        merged.append(
            {
                "api_name": item.api_name,
                "display_name": name,
                "description": desc,
                "hidden": bool(hidden),
                "unlocked": bool(item.unlocked),
                "unlock_time": int(item.unlock_time),
                "icon_handle": int(item.icon_handle or 0),
                "icon_path": icon_path,
                "icon_hash": icon_name if entry is not None else "",
            }
        )
    return merged


def export_handle_icons(api, rows, icon_cache: str, appid: int, size=(64, 64)) -> int:
    """对没有本地图标文件的成就，用 GetAchievementIcon 的句柄导出 PNG。"""
    if not icon_cache:
        return 0
    folder = os.path.join(icon_cache, str(appid))
    exported = 0
    for row in rows:
        if row["icon_path"] or not row["icon_handle"]:
            continue
        safe = _SAFE.sub("_", row["api_name"]) or "icon"
        target = os.path.join(folder, f"{safe}.png")
        if os.path.isfile(target):
            row["icon_path"] = target
            exported += 1
            continue
        data = api.icon_rgba(row["icon_handle"])
        if not data:
            continue
        width, height, rgba = data
        try:
            png = gdiimage.png_from_rgba(rgba, width, height, size=size)
        except Exception:
            continue
        try:
            os.makedirs(folder, exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(png)
        except OSError:
            continue
        row["icon_path"] = target
        exported += 1
    return exported


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    result = {
        "ok": False,
        "appid": args.appid,
        "error": "",
        "stats_ready": False,
        "steamid": "",
        "language": "",
        "vac_banned": False,
        "schema_used": False,
        "achievements": [],
        "unlock": None,
    }

    try:
        runtime = os.path.abspath(args.runtime)
        os.makedirs(runtime, exist_ok=True)
        with open(os.path.join(runtime, "steam_appid.txt"), "w", encoding="ascii") as fh:
            fh.write(str(args.appid))

        # steam_api 从「当前工作目录」读取 steam_appid.txt，因此先切过去
        os.chdir(runtime)

        api = steamapi.SteamApi(runtime, log=lambda _m: None)
        api.load(args.dll, stage=False)
        api.start(args.appid, timeout=args.timeout)

        result["stats_ready"] = api.stats_ready
        result["steamid"] = api.steamid64
        result["vac_banned"] = api.vac_banned_self

        api_items = api.read_achievements(with_icons=not args.no_icons)
        app_language = api.game_language
        result["language"] = app_language

        # 本地 schema（带多语言文本与图标哈希）
        steam_root = args.steam_root
        if not steam_root:
            steam_root = steam.find_steam_root() or ""
        schema_items = schema.load_achievements(steam_root, args.appid) if steam_root else []
        cache = steam.HttpCache(steam_root) if steam_root else None
        result["schema_used"] = bool(schema_items)

        language = args.lang or app_language
        rows = merge(api_items, schema_items, language, cache, args.appid, args.icon_cache)

        if not args.no_icons:
            export_handle_icons(api, rows, args.icon_cache, args.appid)

        result["achievements"] = rows

        if args.lock:
            outcome = api.lock(args.lock)
            result["unlock"] = {
                "ok": outcome["ok"],
                "failed": outcome["failed"],
                "stored": bool(outcome["stored"]),
            }
            api_items = api.read_achievements(with_icons=not args.no_icons)
            rows = merge(api_items, schema_items, language, cache, args.appid, args.icon_cache)
            if not args.no_icons:
                export_handle_icons(api, rows, args.icon_cache, args.appid)
            result["achievements"] = rows

        if args.unlock:
            outcome = api.unlock(args.unlock)
            result["unlock"] = {
                "ok": outcome["ok"],
                "failed": outcome["failed"],
                "stored": bool(outcome["stored"]),
            }
            api_items = api.read_achievements(with_icons=not args.no_icons)
            rows = merge(api_items, schema_items, language, cache, args.appid, args.icon_cache)
            if not args.no_icons:
                export_handle_icons(api, rows, args.icon_cache, args.appid)
            result["achievements"] = rows

        api.stop()
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - 必须把错误带回父进程
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()

    emit(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
