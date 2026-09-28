"""安全专项回归。

四块：

1. **Zip Slip** —— 恢复备份时，zip 成员名里的 ``../`` 不能把文件写到目标目录外面
   （这是本次回归里发现并修掉的真实漏洞）。
2. **存档护栏** —— 工具目录 / 备份目录及其祖先、子孙都拒绝破坏性操作。
3. **密钥** —— DPAPI 加密、密文里不能出现明文、脱敏显示、错熵解不开。
4. **零泄露** —— 程序自己的配置/缓存文件里不能出现云密钥。

合成目录建在**工具目录之外**（护栏会拦下工具目录内的路径），跑完自动清掉。
"""

import json
import os
import shutil
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import saves, secure  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(os.path.dirname(TOOL), "_sectest")
BACKUP = os.path.join(ENV, "backups")
SAVE_DIR = os.path.join(ENV, "saved", "TestGame")

FAILED = []
CHECKS = 0


def check(name, cond, extra=""):
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


# ---------------------------------------------------------------------------
print("=" * 72)
print("1) 路径工具 safe_join —— 挡住 Zip Slip 的入口")
print("=" * 72)
base = os.path.join(ENV, "saved", "TestGame")
check("正常相对路径能拼出来",
      saves.safe_join(base, "sub/slot1.sav") == os.path.join(base, "sub", "slot1.sav"))
check("反斜杠也当分隔符",
      saves.safe_join(base, "sub\\slot1.sav") == os.path.join(base, "sub", "slot1.sav"))
check("挡掉 ../", saves.safe_join(base, "../../evil.txt") is None)
check("挡掉中间夹带的 ../", saves.safe_join(base, "sub/../../evil.txt") is None)
check("挡掉纯 ..", saves.safe_join(base, "..") is None)
check("挡掉反斜杠形式的 ../", saves.safe_join(base, "..\\..\\evil.txt") is None)
check("挡掉绝对路径", saves.safe_join(base, "/etc/passwd") is None)
check("挡掉 Windows 盘符", saves.safe_join(base, "C:/Windows/evil.dll") is None)
check("挡掉空路径", saves.safe_join(base, "") is None)
check("挡掉 ./ 这种空成员", saves.safe_join(base, ".") is None)
check("允许带点的正常文件名",
      saves.safe_join(base, "save.dat.bak") == os.path.join(base, "save.dat.bak"))

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("2) 真·Zip Slip：恢复一个恶意备份，看能不能写到目录外面")
print("=" * 72)
shutil.rmtree(ENV, ignore_errors=True)
os.makedirs(SAVE_DIR, exist_ok=True)
with open(os.path.join(SAVE_DIR, "slot1.sav"), "w", encoding="utf-8") as fh:
    fh.write("real-save")

manager = saves.SaveManager(TOOL, BACKUP)
canary = os.path.join(ENV, "PWNED.txt")             # 目标目录之外（上两级）
outside = os.path.join(ENV, "saved", "PWNED.txt")   # 目标目录的上一级
canary2 = os.path.join(ENV, "PWNED2.txt")           # 反斜杠形式的越界
for path in (canary, outside, canary2):
    if os.path.exists(path):
        os.remove(path)

# 手工搓一个「看着像备份」的恶意 zip：在成员名里塞 ../
# 注意真实备份的成员名是 "0/<存档目录名>/<文件>"（备份时按 base_parent 取相对路径），
# 所以正常成员要带一层 TestGame/。
NAME = "TestGame"
backup_dir = os.path.join(BACKUP, "TestGame_20260101-000000_01")
os.makedirs(backup_dir, exist_ok=True)
evil_zip = os.path.join(backup_dir, saves.DATA_NAME)
with zipfile.ZipFile(evil_zip, "w") as zf:
    zf.writestr(f"0/{NAME}/good.sav", "good")            # 正常成员
    zf.writestr(f"0/{NAME}/sub/deep.sav", "deep")        # 正常子目录
    zf.writestr(f"0/{NAME}/slot1.sav", "restored")       # 正常覆盖
    zf.writestr("0/../../PWNED.txt", "pwned")            # → ENV/PWNED.txt
    zf.writestr("0/../PWNED.txt", "pwned2")              # → saved/PWNED.txt
    zf.writestr("0/..\\..\\PWNED2.txt", "pwned3")        # 反斜杠形式
    zf.writestr("0/C:/Windows/Temp/PWNED3.txt", "pwned4")  # 盘符形式

info = saves.BackupInfo(appid=999999, game="TestGame", folder=backup_dir,
                        sources=[{"index": 0, "path": SAVE_DIR, "is_dir": True}])
result = manager.restore_backup(info)

check("恶意成员被跳过（skipped >= 4）", result.get("skipped", 0) >= 4,
      f"skipped={result.get('skipped')}")
check("没有写到目标目录之外", not os.path.exists(canary), canary)
check("没有写到目标目录的上一级", not os.path.exists(outside), outside)
check("反斜杠形式的越界也被挡住", not os.path.exists(canary2), canary2)
check("盘符形式的越界没落地",
      not os.path.exists(os.path.join("C:\\Windows\\Temp", "PWNED3.txt")))
check("正常成员照常恢复",
      os.path.isfile(os.path.join(SAVE_DIR, "good.sav"))
      and os.path.isfile(os.path.join(SAVE_DIR, "sub", "deep.sav")))
check("正常成员的内容正确",
      open(os.path.join(SAVE_DIR, "good.sav"), encoding="utf-8").read() == "good")
check("目标目录里的旧文件按备份被覆盖",
      open(os.path.join(SAVE_DIR, "slot1.sav"), encoding="utf-8").read() == "restored")

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("3) 存档安全护栏 —— 工具目录 / 备份目录及其祖先子孙")
print("=" * 72)
guarded = [
    (TOOL, "工具目录本身"),
    (os.path.join(TOOL, "sat"), "工具目录的子目录"),
    (os.path.join(TOOL, "sat", "saves.py"), "工具目录里的文件"),
    (os.path.dirname(TOOL), "工具目录的父目录（祖先）"),
    (BACKUP, "备份目录本身"),
    (os.path.join(BACKUP, "x"), "备份目录里的东西"),
    ("", "空路径"),
]
for path, label in guarded:
    try:
        manager.guard(path)
        check(f"拒绝 {label}", False, f"居然放行了 {path!r}")
    except saves.SaveError:
        check(f"拒绝 {label}", True)

try:
    manager.guard(SAVE_DIR)
    check("放行正常的存档目录", True)
except saves.SaveError as exc:
    check("放行正常的存档目录", False, str(exc))
check("is_guarded 与 guard 一致",
      manager.is_guarded(TOOL) and not manager.is_guarded(SAVE_DIR))

# 相对路径 / .. 绕不过护栏
for tricky in (os.path.join(TOOL, "..", "SteamAchieveTool", "sat"),
               TOOL + os.sep + ".." + os.sep + os.path.basename(TOOL)):
    check(f"拒绝经 .. 绕回来的路径 {tricky!r}", manager.is_guarded(tricky))

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("4) 云密钥 —— 加密存储、零明文泄露")
print("=" * 72)
secret_value = "LTAI5tQqWERTyuiopASDFghjklZXCV"      # 假的 AK Secret
payload = {"access_key_id": "LTAI5tFakeAccessKeyId", "access_key_secret": secret_value}

captured = {}


def fake_write(name, value):
    captured[name] = value
    os.environ[name] = value


def fake_delete(name):
    captured.pop(name, None)
    os.environ.pop(name, None)


real_write, real_delete = secure._write_user_env, secure._delete_user_env
secure._write_user_env, secure._delete_user_env = fake_write, fake_delete
# 让 _read_user_env 也走 captured（不然 os.environ 里刚好有同名变量会串味）
real_read = secure._read_user_env
secure._read_user_env = lambda name: captured.get(name, "")
try:
    name = secure.save_secret("__sectest__", payload)
    token = captured.get(name, "")
    check("环境变量名符合约定", name == "SAT_CLOUD___SECTEST__", name)
    check("存的是 DPAPI 密文（dpapi: 前缀）", token.startswith("dpapi:"))
    check("密文里**不含**明文 secret", secret_value not in token)
    check("密文里不含明文 AK ID", payload["access_key_id"] not in token)
    check("密文不是明文 JSON", not token.startswith("{") and "access_key_secret" not in token)

    got = secure.load_secret("__sectest__")
    check("能原样解回来", got == payload, str(got))
    check("secret_source 报 dpapi", secure.secret_source("__sectest__") == "dpapi")

    # 篡改密文必须解不开，而不是悄悄返回垃圾
    secure._write_user_env(name, "dpapi:" + "A" * 40)
    check("密文被篡改后解不开（返回空）", secure.load_secret("__sectest__") == {})

    # 密文换个熵也解不开
    other = secure.protect(b"hello", entropy=b"other-entropy")
    try:
        secure.unprotect(other)          # 用默认熵去解
        check("不同熵的密文解不开", False, "居然解开了")
    except OSError:
        check("不同熵的密文解不开", True)

    rnd = secure.protect(b"round-trip")
    check("DPAPI 往返一致", secure.unprotect(rnd) == b"round-trip")

    secure.clear_secret("__sectest__")
    check("clear 之后读不到", secure.load_secret("__sectest__") == {})
    check("clear 之后 source=none", secure.secret_source("__sectest__") == "none")
finally:
    secure._write_user_env, secure._delete_user_env = real_write, real_delete
    secure._read_user_env = real_read
    os.environ.pop(secure.env_name("__sectest__"), None)

# 脱敏
check("mask 不暴露完整密钥", secret_value not in secure.mask(secret_value))
check("mask 保留首尾便于辨认", secure.mask(secret_value).startswith("LTAI")
      and secure.mask(secret_value).endswith(secret_value[-4:]))
check("mask 处理空值", secure.mask("") == "（未设置）")
check("mask 处理极短值（全打码）", set(secure.mask("abc")) == {"*"})
check("mask(None) 不炸", secure.mask(None) == "（未设置）")

# ---------------------------------------------------------------------------
print()
print("=" * 72)
print("5) 零泄露 —— 程序自己的配置文件里不能有密钥")
print("=" * 72)
SUSPECT_KEYS = ("access_key_secret", "secret_key", "secret_id", "access_key",
                "access_key_id", "password", "token", "secret")
files = ["config.json", "namecache.json", "probe_cache.json", "raritycache.json",
         "_regress_savetest.log"]
hits = []
for fname in files:
    path = os.path.join(TOOL, fname)
    if not os.path.isfile(path):
        continue
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    low = text.lower()
    for key in SUSPECT_KEYS:
        if f'"{key}"' in low:
            hits.append(f"{fname}: {key}")
    if secret_value in text:
        hits.append(f"{fname}: 出现了测试用密钥明文")
check("配置/缓存文件里没有任何密钥字段", not hits, "; ".join(hits))

cfg = json.load(open(os.path.join(TOOL, "config.json"), encoding="utf-8"))
# 白名单是「防止密钥被顺手写进 config」的绊线：以后往 config.json 加新键时，
# 需要同步更新这个集合 —— 更新时先想一下「这个值是不是密钥」。
ALLOWED_CONFIG_KEYS = {
    "steam_root", "steam_api_dll", "proxy", "fetch_icons", "rare_animation",
    "backup_root", "last_restore", "manual_appids", "save_paths", "language",
}
unknown = set(cfg) - ALLOWED_CONFIG_KEYS
check("config.json 顶层的键都在白名单里（新键需登记）", not unknown, str(sorted(unknown)))
# last_restore 是唯一允许嵌套的键：形状必须是 appid → 备份名，不含任何凭据
last_restore = cfg.get("last_restore")
check("last_restore 是 appid → 备份名 的普通映射（不是凭据）",
      last_restore is None or (
          isinstance(last_restore, dict)
          and all(str(k).isdigit() for k in last_restore)
          and all(isinstance(v, str) for v in last_restore.values())),
      str(last_restore))

shutil.rmtree(ENV, ignore_errors=True)

# ---------------------------------------------------------------------------
print()
print("=" * 72)
if FAILED:
    print(f"安全测试失败 {len(FAILED)}/{CHECKS}:")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print(f"安全测试全部通过（{CHECKS} 项）")
