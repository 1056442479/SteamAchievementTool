"""端到端自测：不依赖 GUI，验证各处逻辑。"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import gdiimage, risk, riskdb, steam, steamapi, vdf  # noqa: E402
from sat.store import Store  # noqa: E402

FAILED = []
SKIPPED = []


def check(name, cond, extra=""):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


def skip(name, why=""):
    """环境不满足（比如 Steam 没开）时明确跳过，而不是抛异常。"""
    print(f"[SKIP] {name}{('  ' + why) if why else ''}")
    SKIPPED.append(name)


# 需要 Steam 客户端在跑的检查（读成就 / Init）——没开就跳过，别让整套炸掉
STEAM_OK = steam.is_steam_running()
if not STEAM_OK:
    print("!! Steam 客户端没有运行：标 [SKIP] 的检查会跳过（其余照常）。")
    print("   想要完整结果，先启动 Steam 再跑这一套。")
    print()


print("=" * 70)
print("1) VDF 解析")
print("=" * 70)
text = '''
"root"
{
    "a"   "1"
    "sub"
    {
        "b"  "hello \\"world\\""
        "c"  "line\\nnext"
    }
    // 注释
    "d"  "4"
}
'''
obj = vdf.parse_text(text)
check("文本 VDF 根键", "root" in obj, str(list(obj.keys())))
check("文本 VDF 嵌套", obj.get("root", {}).get("sub", {}).get("b") == 'hello "world"',
      repr(obj.get("root", {}).get("sub", {}).get("b")))
check("文本 VDF 注释后仍解析", obj.get("root", {}).get("d") == "4")

binblob = (
    b"\x00" + b"app\x00"
    + b"\x01" + b"name\x00" + b"Test\x00"
    + b"\x02" + b"num\x00" + (42).to_bytes(4, "little")
    + b"\x08"
    + b"\x08"
)
bobj, _ = vdf.parse_binary(binblob)
check("二进制 KV", bobj.get("app", {}).get("name") == "Test" and bobj["app"]["num"] == 42, str(bobj))

print()
print("=" * 70)
print("2) Steam 探测")
print("=" * 70)
root = steam.find_steam_root()
check("定位 Steam", bool(root), root or "")
libs = steam.library_folders(root) if root else []
check("枚举库", len(libs) >= 1, f"{len(libs)} 个库")
account = steam.current_account(root) if root else steam.SteamAccount()
check("读取账号", bool(account.steamid64), account.display)
check("账号 ID 换算", bool(account.account_id) and account.account_id.isdigit(),
      account.account_id)
# 登录状态必须自洽：没登录时 display 只能说「未登录」，不能冒出账号名
if account.signed_in:
    check("已登录时 display 是账号名", bool(account.display) and "未登录" not in account.display,
          account.display)
else:
    check("未登录时 display 只说未登录", account.display.startswith("未登录"),
          f"{account.display} / {account.offline_reason}")
games = steam.installed_games(libs, include_tools=False) if root else []
check("枚举已安装游戏", len(games) >= 1, f"{len(games)} 个")

icons = [g for g in games if steam.game_assets(root, g.appid).get("icon_small")]
check("找到游戏图标", len(icons) == len(games), f"{len(icons)}/{len(games)}")

dlls = steam.find_steam_api_dll(libs) if root else []
check("找到 steam_api64.dll", bool(dlls), dlls[0] if dlls else "")

cache = steam.HttpCache(root) if root else None
check("HTTP 缓存可用", bool(cache and cache.available))

print()
print("=" * 70)
print("3) 图像管线")
print("=" * 70)
check("GDI+ 可用", gdiimage.gdiplus_available())
tmp = tempfile.mkdtemp(prefix="sat_img_")
try:
    sample = next((steam.game_assets(root, g.appid).get("icon_small") for g in games
                   if steam.game_assets(root, g.appid).get("icon_small")), None)
    if sample:
        png = gdiimage.render_png(path=sample, size=(32, 32), fit="cover")
        check("JPG -> PNG", png[:8] == b"\x89PNG\r\n\x1a\n", f"{len(png)} bytes")
    rgba = bytes([255, 0, 0, 255] * 16)
    png2 = gdiimage.png_from_rgba(rgba, 4, 4, size=(16, 16))
    check("RGBA -> PNG", png2[:8] == b"\x89PNG\r\n\x1a\n", f"{len(png2)} bytes")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
print("=" * 70)
print("4) 风险引擎（合成目录）")
print("=" * 70)
fake = tempfile.mkdtemp(prefix="sat_risk_")
try:
    os.makedirs(os.path.join(fake, "EasyAntiCheat"), exist_ok=True)
    open(os.path.join(fake, "EasyAntiCheat", "EasyAntiCheat_x64.dll"), "wb").write(b"x")
    os.makedirs(os.path.join(fake, "Binaries", "Win64"), exist_ok=True)
    open(os.path.join(fake, "Binaries", "Win64", "steam_api64.dll"), "wb").write(b"x")
    report = risk.analyze(999999, "Fake EAC Game", fake, scan_files=True)
    check("检测到 EAC", any("Easy Anti-Cheat" in a for a in report.anti_cheat), str(report.anti_cheat))
    check("检测到 steam_api64.dll（深层）", report.uses_steamworks)
    check("EAC -> medium 及以上", report.level in ("medium", "high", "extreme"), report.level)

    report2 = risk.analyze(730, "Counter-Strike 2", "", scan_files=False)
    check("CS2 命中 VAC", report2.vac_protected)
    check("CS2 为低风险（VAC 不影响成就）", report2.level == "low", report2.level)

    report3 = risk.analyze(271590, "GTA V", "", scan_files=False)
    check("GTA V 极高风险", report3.level == "extreme", report3.level)
    check("GTA V 有封禁结论", "风险" in report3.ban_verdict, report3.ban_verdict[:40])

    report4 = risk.analyze(424242, "Indie Game", "", scan_files=False)
    check("未知单机 -> 安全", report4.level == "safe", report4.level)

    restored = risk.RiskReport.from_dict(999999, report.to_dict())
    check("风险报告可序列化", restored.anti_cheat == report.anti_cheat)
finally:
    shutil.rmtree(fake, ignore_errors=True)

print()
print("=" * 70)
print("5) SteamAPI 绑定")
print("=" * 70)
if not STEAM_OK:
    skip("SteamAPI 绑定（SteamAPI_Init 需要 Steam 客户端在运行）")
elif dlls:
    api = steamapi.SteamApi(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime"))
    api.load(dlls[0])
    check("加载 DLL", api.loaded, f"v{api.dll_version}")
    check("解析接口版本", bool(api._acc_stats), str(api._acc_stats))
    exports = steamapi.load_pe_exports(dlls[0])
    check("PE 导出解析", len(exports) > 500, f"{len(exports)} 个导出")
    need = [
        "SteamAPI_ISteamUserStats_SetAchievement",
        "SteamAPI_ISteamUserStats_StoreStats",
        "SteamAPI_ISteamUserStats_GetAchievementAndUnlockTime",
    ]
    missing = [n for n in need if n not in exports]
    check("关键导出齐全", not missing, str(missing))

print()
print("=" * 70)
print("6) Store 读写")
print("=" * 70)
tmpdir = tempfile.mkdtemp(prefix="sat_store_")
try:
    st = Store(tmpdir)
    st.add_manual(123456)
    check("手动添加持久化", Store(tmpdir).manual_appids == [123456])
    st.set_risk(1, {"level": "safe"})
    cached = Store(tmpdir).get_risk(1)
    check("风险缓存", bool(cached) and cached.get("level") == "safe", str(cached))
finally:
    shutil.rmtree(tmpdir, ignore_errors=True)

print()
print("=" * 70)
print("7) 手动添加：从路径推断 AppID")
print("=" * 70)
by_id = {g.appid: g for g in games}
samples = []
if 1627720 in by_id:
    samples.append((by_id[1627720].install_path, 1627720))
    samples.append((os.path.join(by_id[1627720].install_path, "LiesofP", "Binaries", "Win64"), 1627720))
if 3167020 in by_id:
    samples.append((os.path.join(by_id[3167020].install_path, "Duckov_Data", "Plugins", "x86_64"), 3167020))
samples += [
    (r"C:\Windows", None),
    (r"C:\Windows\System32\notepad.exe", None),
    ("", None),
    (r"Z:\definitely\not\here", None),
]
for path, want in samples:
    got = steam.detect_appid_from_path(path, games)
    check(f"推断 {os.path.basename(path) or path!r}", got == want, f"-> {got} (期望 {want})")

print()
print("=" * 70)
print("8) 多游戏探测回归（每个游戏必须是独立子进程）")
print("=" * 70)
# 回归背景：steam_api 会把首次 Init 的 appid 锁死在进程内，
# 同进程内 Shutdown 后改写 steam_appid.txt 再 Init 仍然返回第一个 appid 的数据。
# 早期版本因此在 GUI 里让所有游戏都显示同一个游戏的成就，这里专门守住这一点。
TOOL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
client = steamapi.ProbeClient(TOOL_ROOT, os.path.join(TOOL_ROOT, "runtime"))
for candidate in dlls:
    usable, _detail = steamapi.validate_dll(candidate)
    if usable:
        client.set_dll(candidate)
        break
if not client.available:
    check("ProbeClient 就绪", False, "没有可用的 steam_api64.dll")
elif not STEAM_OK:
    skip("多游戏探测回归（需要 Steam 客户端在运行）")
else:
    targets = [g for g in games if g.appid in (1145350, 1627720, 431960, 1623730)]
    if len(targets) < 2:
        targets = games[:3]
    results = []
    for game in targets:
        try:
            data = client.probe(game.appid)
        except steamapi.SteamApiError as exc:
            results.append((game, None, str(exc)))
            continue
        results.append((game, data["achievements"], ""))

    ok_items = [(g, items) for g, items, err in results if items is not None]
    failures = [(g, err) for g, items, err in results if items is None]
    check("探测全部成功", not failures,
          "; ".join(f"{g.name}: {e}" for g, e in failures) or f"{len(ok_items)} 个游戏")

    namesets = [frozenset(a.api_name for a in items) for _g, items in ok_items]
    nonempty = [s for s in namesets if s]
    check("各游戏成就集合互不相同", len(set(nonempty)) == len(nonempty),
          f"{len(set(nonempty))} 个不同集合 / {len(nonempty)} 个非空")

    for game, items in ok_items:
        got = sum(1 for a in items if a.unlocked)
        print(f"        · {game.name:<34} 成就={len(items):<4} 已解锁={got}")

    # 至少两个游戏的成就数不同，否则很可能又退化成“全都一样”
    counts = {len(items) for _g, items in ok_items}
    check("成就数量并非全部相同", len(counts) > 1 or len(ok_items) < 2, f"数量集合={counts}")

print()
print("=" * 70)
print("9) 本地 schema：多语言名称 / 描述 / 图标哈希 / 顺序")
print("=" * 70)
from sat import schema  # noqa: E402

cache_http = steam.HttpCache(root) if root else None
with_schema = 0
total_entries = 0
cn_names = 0
descs = 0
icons = 0
icon_cached = 0
for game in games:
    entries = schema.load_achievements(root, game.appid) if root else []
    if not entries:
        continue
    with_schema += 1
    total_entries += len(entries)
    cn_names += sum(1 for e in entries if any("\u4e00" <= c <= "\u9fff" for c in e.name_for("schinese")))
    descs += sum(1 for e in entries if e.description_for("schinese"))
    icons += sum(1 for e in entries if e.icon)
    if cache_http is not None:
        icon_cached += sum(1 for e in entries if e.icon and cache_http.icon_path(game.appid, e.icon))

check("存在本地 schema 的游戏", with_schema >= 1, f"{with_schema}/{len(games)} 个")
if total_entries:
    print(f"        共 {total_entries} 条成就定义")
    print(f"        中文名 {cn_names}/{total_entries}   中文描述 {descs}/{total_entries}   "
          f"图标哈希 {icons}/{total_entries}")
    check("中文名称覆盖率 ≥ 90%", cn_names / total_entries >= 0.9,
          f"{cn_names / total_entries:.0%}")
    check("中文描述覆盖率 ≥ 85%", descs / total_entries >= 0.85,
          f"{descs / total_entries:.0%}")
    check("图标哈希覆盖率 ≥ 95%", icons / total_entries >= 0.95,
          f"{icons / total_entries:.0%}")

# 顺序必须与 API 索引顺序一致（即 Steam 的显示顺序）
if root and client.available and STEAM_OK:
    compare = next((g for g in games if schema.load_achievements(root, g.appid)), None)
    if compare is not None:
        api_names = [a.api_name for a in client.probe(compare.appid)["achievements"]]
        schema_names = [e.api_name for e in schema.load_achievements(root, compare.appid)]
        check(f"schema 顺序 == API 顺序（{compare.name}）", schema_names == api_names,
              f"{len(schema_names)} vs {len(api_names)}")

print()
print("=" * 70)
print("10) 全成就缓存策略")
print("=" * 70)
from sat import ui as ui_mod  # noqa: E402


class _G:
    def __init__(self, appid, perfect, probed=True, tool=False):
        self.appid = appid
        self.name = f"Game{appid}"
        self.probed = probed
        self.perfect = perfect
        self.is_tool = tool


samples = [
    _G(1, perfect=True),            # 已全成就 -> 应跳过
    _G(2, perfect=False),           # 未完成   -> 应探测
    _G(3, perfect=False, probed=False),   # 未探测 -> 应探测
    _G(228980, perfect=False, tool=True),  # 工具项  -> 不在范围内
]
targets, skipped = ui_mod.probe_targets(samples, force=False)
check("全成就游戏被跳过", [g.appid for g in skipped] == [1], str([g.appid for g in skipped]))
check("未完成的游戏仍会探测", sorted(g.appid for g in targets) == [2, 3],
      str(sorted(g.appid for g in targets)))
check("工具项被排除", all(not g.is_tool for g in targets))

targets_force, skipped_force = ui_mod.probe_targets(samples, force=True)
check("force=True 时不跳过", not skipped_force and len(targets_force) == 3,
      f"targets={[g.appid for g in targets_force]}")

print()
print("=" * 70)
if SKIPPED:
    print(f"跳过 {len(SKIPPED)} 项（环境不满足）：{SKIPPED}")
if FAILED:
    print(f"失败 {len(FAILED)} 项: {FAILED}")
    sys.exit(1)
print("全部通过" + ("（有跳过项）" if SKIPPED else ""))
