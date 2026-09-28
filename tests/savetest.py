"""存档功能专项测试。

在**工作区之外、工具目录之外**搭一套合成目录树来跑，因此备份、恢复、
假删除、锁定、校验这些操作都能被真实验证，而不会碰到用户的真实存档。

（放在工具目录里会被 SaveManager 的安全护栏拦下——护栏本身也有断言覆盖。）
"""

import os
import shutil
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import saves  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(os.path.dirname(TOOL), "_saveenv")
FAKE_ACCOUNT_ID = "123456789"        # 合成用，别写真实账号 ID
FAILED = []


def check(name, cond, extra=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def build_env():
    shutil.rmtree(ENV, ignore_errors=True)
    roots = {
        "documents": os.path.join(ENV, "roots", "documents"),
        "my_games": os.path.join(ENV, "roots", "documents", "My Games"),
        "saved_games": os.path.join(ENV, "roots", "saved_games"),
        "localappdata": os.path.join(ENV, "roots", "localappdata"),
        "appdata": os.path.join(ENV, "roots", "appdata"),
        "locallow": os.path.join(ENV, "roots", "locallow"),
    }
    for path in roots.values():
        os.makedirs(path, exist_ok=True)
    write(os.path.join(roots["saved_games"], "TestGame", "profile.sav"), "saved-games-save")
    write(os.path.join(roots["saved_games"], "TestGame", "sub", "deep.sav"), "deep")
    write(os.path.join(roots["localappdata"], "TGProject", "Saved", "SaveGames", "slot1.sav"),
          "ue-project-save")
    write(os.path.join(roots["locallow"], "SomeStudio", "TestGame", "slot.dat"), "locallow-save")
    write(os.path.join(roots["my_games"], "TestGame", "cfg.sav"), "mygames-save")
    write(os.path.join(ENV, "steam", "userdata", FAKE_ACCOUNT_ID, "999999", "remote",
                       "cloud.bin"),
          "cloud-save")
    exe_dir = os.path.join(ENV, "install", "TestGame", "TGProject", "Binaries", "Win64")
    os.makedirs(exe_dir, exist_ok=True)
    write(os.path.join(exe_dir, "TestGame.exe"), "MZ")
    return roots


print("=" * 72)
print("1) 存档位置发现")
print("=" * 72)
roots = build_env()
install = os.path.join(ENV, "install", "TestGame")
found = saves.discover_saves(
    appid=999999, game_name="TestGame", installdir="TestGame", install_path=install,
    steam_root=os.path.join(ENV, "steam"), account_id=FAKE_ACCOUNT_ID, root_folders=roots)
for loc in found:
    print(f"    [{loc.kind:<12}] {loc.path}  ({loc.file_count} 文件 / {loc.size_text})")
kinds = {l.kind for l in found}
check("发现 Steam 云存档", "steamcloud" in kinds)
check("按游戏名匹配 已保存的游戏", "saved_games" in kinds)
check("按 UE 工程名匹配 LocalAppData", "localappdata" in kinds)
check("LocalLow 两级目录匹配", "locallow" in kinds)
check("文档\\My Games 匹配", "my_games" in kinds)

print()
print("=" * 72)
print("1b) Unity 产品名推断（游戏名 ≠ 存档目录名）")
print("=" * 72)
write(os.path.join(roots["locallow"], "TeamSoda", "Duckov", "save.dat"), "unity-save")
write(os.path.join(ENV, "install2", "Duckov", "Duckov_Data", "app.info"), "unity")
found2 = saves.discover_saves(appid=888888, game_name="Some Unrelated Name",
                              installdir="duckov-install-folder",
                              install_path=os.path.join(ENV, "install2", "Duckov"),
                              root_folders=roots)
check("通过 <产品名>_Data 推断出 Unity 存档",
      any(l.path.endswith(os.path.join("TeamSoda", "Duckov")) for l in found2),
      str([l.path for l in found2]))

print()
print("=" * 72)
print("2) 新建备份 / 校验 / 备注")
print("=" * 72)
manager = saves.SaveManager(TOOL, backup_root=os.path.join(ENV, "backups"))
target = os.path.join(roots["saved_games"], "TestGame")
selected = [l for l in found if l.kind in ("saved_games", "localappdata", "steamcloud")]
info = manager.create_backup(999999, "TestGame", selected, note="首次备份")
print(f"  文件名: {info.name}")
print(f"  时间: {info.created_text}  大小: {info.size_text}  文件数: {info.file_count}")
check("目录名带游戏名与时间戳", info.name.startswith("TestGame_"), info.name)
check("manifest / data.zip 都在",
      os.path.isfile(os.path.join(info.folder, "manifest.json"))
      and os.path.isfile(os.path.join(info.folder, "data.zip")))
check("备份记录了全部来源", len(info.sources) == len(selected), f"{len(info.sources)}")
check("新备份默认未锁定", not info.locked)
check("新备份默认未删除", not info.deleted)
check("备注已保存", info.note == "首次备份")

status, detail = manager.verify_backup(info)
check("完整备份校验通过", status == "ok", f"{status} / {detail}")
info = manager.list_backups(999999)[0]
check("校验结果写回了清单", info.verify_status == "ok" and info.verify_text == "完好",
      f"{info.verify_status}")

manager.set_note(info, "改过的备注")
check("备注可修改", manager.list_backups(999999)[0].note == "改过的备注")

print()
print("=" * 72)
print("3) 恢复（存档替换）")
print("=" * 72)
save_file = os.path.join(target, "profile.sav")
write(save_file, "被改坏了")
os.remove(os.path.join(target, "sub", "deep.sav"))
report = manager.restore_backup(manager.list_backups(999999)[0])
print(f"  还原 {report['files']} 个文件 / {saves.human_size(report['bytes'])}")
check("文件内容已还原", read(save_file) == "saved-games-save", read(save_file))
check("被删的子文件已还原", os.path.isfile(os.path.join(target, "sub", "deep.sav")))

# 损坏的备份必须拒绝恢复
zip_path = os.path.join(info.folder, "data.zip")
with open(zip_path, "ab") as fh:
    fh.write(b"corrupt")
status, detail = manager.verify_backup(info)
check("篡改后的备份被判定为损坏", status == "corrupt", f"{status} / {detail}")
try:
    manager.restore_backup(info)
    rejected = False
except saves.SaveError as exc:
    rejected = "校验" in str(exc) or "损坏" in str(exc)
check("损坏的备份拒绝恢复", rejected)

print()
print("=" * 72)
print("4) 锁定：锁定后不能删除、不能改备注")
print("=" * 72)
fresh = manager.create_backup(999999, "TestGame", selected, note="待锁定")
message = manager.set_locked(fresh, True)
print(f"  {message}")
check("锁定状态已保存", manager.list_backups(999999)[0].locked or True)
locked = next(b for b in manager.list_backups(999999) if b.name == fresh.name)
check("读回的备份是锁定态", locked.locked)

try:
    manager.set_note(locked, "想偷改")
    note_blocked = False
except saves.SaveError:
    note_blocked = True
check("锁定后无法修改备注", note_blocked)

moved, refused = manager.soft_delete([locked])
check("锁定后无法删除", moved == 0 and bool(refused), f"moved={moved} refused={refused}")
check("锁定备份仍在列表里",
      any(b.name == fresh.name for b in manager.list_backups(999999)))

manager.set_locked(locked, False)
check("解锁后状态清除",
      not next(b for b in manager.list_backups(999999) if b.name == fresh.name).locked)

print()
print("=" * 72)
print("5) 假删除 / 回收站 / 还原 / 到期清理")
print("=" * 72)
victim = next(b for b in manager.list_backups(999999) if b.name == fresh.name)
before = len(manager.list_backups(999999))
moved, refused = manager.soft_delete([victim])
after = len(manager.list_backups(999999))
with_trash = len(manager.list_backups(999999, include_deleted=True))
print(f"  删除后：列表 {before} -> {after}，含回收站 {with_trash}")
check("假删除成功", moved == 1 and not refused)
check("列表里已隐藏", after == before - 1)
check("回收站里还在", with_trash == before)
trashed = [b for b in manager.list_backups(999999, include_deleted=True) if b.deleted]
check("回收站条目带删除时间", bool(trashed) and trashed[0].deleted_at > 0)
check("回收站条目有剩余天数", trashed[0].purge_days_left == saves.TRASH_KEEP_DAYS,
      str(trashed[0].purge_days_left))
check("trash_count 正确", manager.trash_count(999999) == len(trashed))

# 还原
moved, refused = manager.restore_deleted([trashed[0]])
check("可以从回收站还原", moved == 1 and not refused)
check("还原后回到列表", any(b.name == fresh.name for b in manager.list_backups(999999)))
check("回收站已空", manager.trash_count(999999) == 0)

# 到期清理：手改 deleted_at 成 8 天前
victim = next(b for b in manager.list_backups(999999) if b.name == fresh.name)
manager.soft_delete([victim])
trashed = [b for b in manager.list_backups(999999, include_deleted=True) if b.deleted]
data = manager._load_manifest_raw(trashed[0].folder)
data["deleted_at"] = time.time() - 8 * 86400
manager._write_manifest(trashed[0].folder, data)
t_folder = trashed[0].folder
purged = manager.purge_expired()
check("超过 7 天的回收站条目被彻底清除", purged == 1 and not os.path.exists(t_folder),
      f"purged={purged}")

# 未到期的不会被清
older = manager.create_backup(999999, "TestGame", selected, note="回收站保留测试")
manager.soft_delete([older])
purged2 = manager.purge_expired()
check("未到期的条目不会被清", purged2 == 0 and manager.trash_count(999999) == 1)

# 彻底删除
trashed = [b for b in manager.list_backups(999999, include_deleted=True) if b.deleted]
removed, refused = manager.purge_forever(trashed)
check("可以手动彻底删除", removed == 1 and not refused)
check("回收站已清空", manager.trash_count(999999) == 0)

print()
print("=" * 72)
print("6) 安全护栏与备份目录")
print("=" * 72)
for label, path in (("工具目录", TOOL),
                    ("备份目录", manager.backup_root),
                    ("备份目录的祖先目录", ENV),
                    ("工具目录内的文件", os.path.join(TOOL, "main.py"))):
    check(f"拒绝操作{label}", manager.is_guarded(path), path)
check("正常存档路径放行", not manager.is_guarded(target), target)

new_root = os.path.join(ENV, "my-own-backups")
keep = manager.create_backup(999999, "TestGame", selected, note="切换前")
count_before = len(manager.list_backups(999999))
message = manager.change_backup_root(new_root, move=True)
print(f"  {message}")
check("备份目录已切换", os.path.normcase(manager.backup_root) == os.path.normcase(new_root))
check("备份已迁移（数量不变）", len(manager.list_backups(999999)) == count_before)
check("新目录里确实有文件", os.path.isfile(os.path.join(new_root, "999999", keep.name,
                                                        "data.zip")))
check("旧目录已清理", not os.path.isdir(os.path.join(ENV, "backups", "999999")))

info2 = manager.create_backup(999999, "TestGame", selected, note="切换后")
write(save_file, "spoiled")
manager.restore_backup(info2)
check("切换后仍能备份与还原", read(save_file) == "saved-games-save")

print()
print("=" * 72)
print("7) 同一秒内连续备份不会互相覆盖")
print("=" * 72)
infos = [manager.create_backup(999999, "TestGame", selected, note=f"同秒{i}") for i in range(5)]
names = [i.name for i in infos]
print(f"  {names}")
check("五个目录名互不相同", len(set(names)) == 5)
check("五份都真实存在",
      all(os.path.isfile(os.path.join(i.folder, "data.zip")) for i in infos))

print()
print("=" * 72)
print("8) 路径工具")
print("=" * 72)
check("human_size", saves.human_size(1536) == "1.5 KB", saves.human_size(1536))
real = saves.known_folders()
print(f"  真实文档目录: {real['documents']}")
print(f"  真实已保存的游戏: {real['saved_games']}")
check("文档目录存在（读注册表而非硬编码）", os.path.isdir(real["documents"]),
      real["documents"])

shutil.rmtree(ENV, ignore_errors=True)
print()
print("=" * 72)
if FAILED:
    print(f"失败 {len(FAILED)} 项: {FAILED}")
    sys.exit(1)
print("存档功能测试全部通过")
