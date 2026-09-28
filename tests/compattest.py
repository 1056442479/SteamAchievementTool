"""适用性 / 兼容性回归。

覆盖「换个环境还能不能用」这一类问题：

1. **缩放** —— DPI 感知开关、px() 换算、字体挑选；2K@150% 与 100% 都不能崩。
2. **Windows / Python 位数** —— steam_api64.dll 是 64 位，32 位 Python 必须被挡住；
   PE 头里的 machine 字段要和本进程位数对得上。
3. **没有 Steam / 没有网** —— 各处必须优雅降级，不能抛异常、不能卡死。
4. **DLL 缺失或损坏** —— validate_dll 必须拒绝，ProbeClient 要报 available=False。
5. **奇怪路径** —— 中文、空格、超长目录名下的备份 / 恢复 / 校验。
6. **绿色包自包含** —— 打出来的 zip 里必须有 python 运行时，启动脚本不能引用开发机路径。

合成目录建在工具目录之外（护栏会拦工具目录内的路径），跑完清掉。
"""

import json
import os
import shutil
import struct
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import dpi, icons, rarity, saves, steam, steamapi, storedata  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(os.path.dirname(TOOL), "_compattest")

FAILED = []
CHECKS = 0


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


def section(title):
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


# ---------------------------------------------------------------------------
section("1) 缩放 / DPI —— 2K@150% 与 100% 都必须能正常工作")
scale = dpi.enable_dpi_awareness()
print(f"       探测到的缩放 = {scale}")
check("缩放是正数", isinstance(scale, float) and scale > 0, str(scale))
check("缩放落在合理区间 (0.5~4.0)", 0.5 <= scale <= 4.0, str(scale))

import tkinter  # noqa: E402
from sat import ui  # noqa: E402
from sat import widgets  # noqa: E402

root = tkinter.Tk()
root.withdraw()
for s in (1.0, 1.25, 1.5, 2.0):
    probe = ui.App.__new__(ui.App)          # 只要 px()，不建整个窗口
    probe.scale = s
    vals = [probe.px(v) for v in (1, 2, 9, 44, 66, 120)]
    ok = all(isinstance(v, int) and v >= 1 for v in vals)
    monotonic = vals == sorted(vals)
    check(f"scale={s}: px() 返回正整数且单调", ok and monotonic, str(vals))
probe = ui.App.__new__(ui.App)
probe.scale = 1.5
check("scale=1.5 的换算正确（44→66）", probe.px(44) == 66, str(probe.px(44)))
probe.scale = 1.0
check("scale=1.0 不放大", probe.px(44) == 44)

font = ui.pick_font(root, 13)
check("pick_font 能挑到可用字体", isinstance(font, tuple) and len(font) >= 2, str(font))
font2 = ui.pick_font(root, 13, bold=True)
check("bold 变体可用", isinstance(font2, tuple) and len(font2) >= 2, str(font2))
root.destroy()

# ---------------------------------------------------------------------------
section("2) 位数匹配 —— steam_api64.dll 是 64 位，32 位 Python 必须被挡住")
bitness = struct.calcsize("P") * 8
print(f"       本进程 Python 位数 = {bitness}")
check("本机 Python 是 64 位（工具要求）", bitness == 64, f"{bitness} 位")

dll = os.path.join(TOOL, "runtime", "steam_api64.dll")
if os.path.isfile(dll):
    with open(dll, "rb") as fh:
        head = fh.read(0x400)
    pe_off = struct.unpack_from("<I", head, 0x3C)[0]
    machine = struct.unpack_from("<H", head, pe_off + 4)[0]
    names = {0x014C: "x86(32位)", 0x8664: "x64", 0xAA64: "ARM64"}
    print(f"       {os.path.basename(dll)} PE machine = 0x{machine:04X} "
          f"({names.get(machine, '未知')})")
    check("附带 DLL 是 64 位", machine != 0x014C, names.get(machine, hex(machine)))
    valid, detail = steamapi.validate_dll(dll)
    check("validate_dll 接受真 DLL", valid, str(detail)[:60])
    check("能解析出成就相关导出",
          "SteamAPI_ISteamUserStats_SetAchievement"
          in set(steamapi.load_pe_exports(dll)))
else:
    print("（没有 runtime/steam_api64.dll，跳过；绿色版里由用户机器上的游戏提供）")

# 32 位 PE 必须被拒
fake = os.path.join(ENV, "fake32.dll")
os.makedirs(ENV, exist_ok=True)
head = bytearray(0x400)
head[0:2] = b"MZ"
struct.pack_into("<I", head, 0x3C, 0x80)
head[0x80:0x84] = b"PE\0\0"
struct.pack_into("<H", head, 0x84, 0x014C)          # i386
with open(fake, "wb") as fh:
    fh.write(bytes(head))
ok, why = steamapi.validate_dll(fake)
check("validate_dll 拒绝 32 位 DLL", not ok, str(why)[:60])
ok, why = steamapi.validate_dll(os.path.join(ENV, "not-exist.dll"))
check("validate_dll 拒绝不存在的文件", not ok)
os.makedirs(os.path.join(ENV, "garbage.dll"), exist_ok=True)
ok, why = steamapi.validate_dll(os.path.join(ENV, "garbage.dll"))
check("validate_dll 拒绝目录当文件", not ok)

client = steamapi.ProbeClient(TOOL, os.path.join(TOOL, "runtime"))
check("没设 DLL 时 client.available = False", client.available is False)
client.set_dll(fake)
check("设成 32 位 DLL 后仍然不可用", client.available is False)

# ---------------------------------------------------------------------------
section("3) 离线 / 无 Steam —— 必须优雅降级，不能抛异常")
real_online = storedata.is_online
real_fetch = rarity.RarityStore.fetch
real_icon_hosts = icons.IconStore._alive_hosts
try:
    storedata.is_online = lambda *a, **k: False
    check("storedata.is_online() 离线时返回 False", storedata.is_online() is False)

    resolver = storedata.NameResolver(TOOL)
    resolver._opener = None          # 任何真网络调用都会炸，用来证明没走网络
    hit = resolver.cached(999999, "schinese")
    check("离线时取名字走缓存不抛异常", hit is None or isinstance(hit, str))

    store = rarity.RarityStore(TOOL)
    store.fetch = lambda appid: None
    store._cache.pop("999998", None)
    got = store.build_map(999998, allow_network=True)
    check("离线时稀有度返回空字典而不是抛异常", got == {})
    check("离线失败被记下来（之后 6 小时不重试）",
          store.needs_refresh(999998) is False)
    store._cache.pop("999998", None)
    store.save()

    ic = icons.IconStore(TOOL)
    ic.fetch = lambda appid, name, size=64: ""
    got = ic.fetch_many(999999, ["a", "b", "c"], workers=3)
    check("离线时批量补图标返回空字典", got == {})

    ic2 = icons.IconStore(TOOL)
    ic2._net_down_until = time.time() + 999      # 强制熔断
    check("熔断时不给任何主机", ic2._alive_hosts() == [])
    check("熔断状态可查询", ic2.network_penalised() is True)
    ic2.reset_network()
    check("reset 后恢复", ic2.network_penalised() is False)

    # 没有 Steam：find_steam_root 不能抛，最多返回空
    root_path = steam.find_steam_root()
    check("find_steam_root 不抛异常", isinstance(root_path, str), repr(root_path))
finally:
    storedata.is_online = real_online
    rarity.RarityStore.fetch = real_fetch
    icons.IconStore._alive_hosts = real_icon_hosts

# ---------------------------------------------------------------------------
section("4) 奇怪路径 —— 中文 / 空格 / 超长目录名下备份恢复")
shutil.rmtree(ENV, ignore_errors=True)
weird = os.path.join(ENV, "存档 目录 with spaces",
                     "一个非常非常长的游戏名字用来测试路径长度限制" * 2)
os.makedirs(os.path.join(weird, "sub dir"), exist_ok=True)
with open(os.path.join(weird, "存档 文件 name.sav"), "w", encoding="utf-8") as fh:
    fh.write("中文内容")
with open(os.path.join(weird, "sub dir", "深层文件.dat"), "w", encoding="utf-8") as fh:
    fh.write("deep")

backup_root = os.path.join(ENV, "backups")
manager = saves.SaveManager(TOOL, backup_root)
check("超长中文路径没被护栏误伤", not manager.is_guarded(weird),
      f"len={len(weird)}")
loc = saves.SaveLocation(appid=999999, path=weird, kind="custom", label="中文 路径")
try:
    info = manager.create_backup(999999, "测试 游戏", [loc], note="中文备注")
    check("中文/空格/超长路径能备份成功", bool(info.folder))
    print(f"       备份目录：{info.name}")
    check("备份里有文件", info.file_count >= 2, f"{info.file_count} 个文件")
except Exception as exc:  # noqa: BLE001
    check("中文/空格/超长路径能备份成功", False, f"{type(exc).__name__}: {exc}")
    info = None

if info is not None and os.path.isdir(weird):
    with open(os.path.join(weird, "存档 文件 name.sav"), "w", encoding="utf-8") as fh:
        fh.write("被改坏")
    try:
        result = manager.restore_backup(info)
        back = open(os.path.join(weird, "存档 文件 name.sav"), encoding="utf-8").read()
        check("中文路径能恢复还原", back == "中文内容", repr(back))
        check("深层文件也恢复了",
              os.path.isfile(os.path.join(weird, "sub dir", "深层文件.dat")))
        check("恢复报告里没有被跳过的成员", result.get("skipped", 0) == 0,
              str(result.get("skipped")))
    except Exception as exc:  # noqa: BLE001
        check("中文路径能恢复还原", False, f"{type(exc).__name__}: {exc}")
else:
    check("中文路径能恢复还原", False, "备份没成功，跳过恢复")

# 只读文件也要能覆盖（存档常见）
try:
    target = os.path.join(weird, "存档 文件 name.sav")
    os.chmod(target, 0o444)
    check("只读存档能被识别", saves.has_readonly(target))
    saves.clear_readonly(target)
    check("只读属性可被清掉", not saves.has_readonly(target))
except OSError as exc:
    check("只读属性处理", False, str(exc))

# ---------------------------------------------------------------------------
section("5) 绿色包自包含 —— 没有 Python 的机器也能跑")
zips = []
dist = os.path.join(TOOL, "dist")
if os.path.isdir(dist):
    zips = [os.path.join(dist, n) for n in os.listdir(dist) if n.endswith(".zip")]
if zips:
    zpath = max(zips, key=os.path.getmtime)
    print(f"       检查 {os.path.basename(zpath)}"
          f"（{os.path.getsize(zpath) / 1048576:.1f} MB）")
    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
        need = ["main.py", "sat/ui.py", "assets/icon.ico",
                "python/python.exe", "python/pythonw.exe", "python/DLLs/_tkinter.pyd"]
        for item in need:
            check(f"包内有 {item}",
                  any(n.endswith(item) for n in names),
                  f"{len(names)} 个条目")
        check("包内有 tcl/tk 资源",
              any("python/tcl/tk8.6" in n for n in names))
        # 启动脚本不能引用开发机绝对路径
        for member in ("启动(无控制台).vbs", "启动.bat"):
            hit = [n for n in names if n.endswith(member)]
            if not hit:
                check(f"包内有 {member}", False)
                continue
            text = zf.read(hit[0]).decode("utf-8", "replace")
            check(f"{member} 里没有 E:\\SteamAchieveTool 这类开发机路径",
                  "SteamAchieveTool" not in text.replace("SteamAchieveTool/", ""),
                  text[:80].replace("\n", " "))
            if member.endswith(".vbs"):
                check(f"{member} 优先用包内 pythonw",
                      "python" in text.lower() and "pythonw.exe" in text)
            else:
                check(f"{member} 优先用包内 python",
                      "python\\python.exe" in text or "python\\\\python.exe" in text)
        # 包内不能带密钥/缓存
        for leak in ("config.json", "raritycache.json", "namecache.json"):
            check(f"包内不含 {leak}（本机私有数据）",
                  not any(n.endswith(leak) for n in names))
else:
    print("（dist 里没有 zip，跳过；跑 打包绿色版.bat 生成）")

# ---------------------------------------------------------------------------
section("6) Windows 版本 / 运行环境自述")
print(f"       Python      : {sys.version.split()[0]} ({struct.calcsize('P') * 8} 位)")
print(f"       平台        : {sys.platform}")
try:
    import platform
    print(f"       系统        : {platform.system()} {platform.release()} "
          f"{platform.version()}  架构={platform.machine()}")
except Exception as exc:  # noqa: BLE001
    print(f"       系统        : 取不到（{type(exc).__name__}）")
check("运行在 Windows 上（工具只支持 Windows）", sys.platform.startswith("win"))
check("Windows 是 NT 内核（xp 以上才有 gdiplus/DPAPI）",
      sys.getwindowsversion().major >= 6,
      f"NT {sys.getwindowsversion().major}.{sys.getwindowsversion().minor}")

shutil.rmtree(ENV, ignore_errors=True)

# ---------------------------------------------------------------------------
print()
print("=" * 72)
if FAILED:
    print(f"适用性测试失败 {len(FAILED)}/{CHECKS}:")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print(f"适用性测试全部通过（{CHECKS} 项）")
