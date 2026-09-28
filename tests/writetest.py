"""写入路径验证：对「已解锁」成就做幂等解锁，确认链路可用且不改变账号状态。

选择已解锁的成就意味着写入前后状态完全一致（Steam 不会改动已有的解锁时间），
因此可以安全地验证解锁链路，而不会真正解锁任何新成就。

**不会**调用回退（ClearAchievement），因为那会永久丢失原有的解锁时间。
回退链路只做「所需导出是否存在」的静态检查。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import steam, steamapi  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPID = int(sys.argv[1]) if len(sys.argv) > 1 else 1145350

root = steam.find_steam_root()
client = steamapi.ProbeClient(TOOL, os.path.join(TOOL, "runtime"), steam_root=root,
                              language="schinese")
for path in steam.find_steam_api_dll(steam.library_folders(root)):
    ok, _detail = steamapi.validate_dll(path)
    if ok:
        client.set_dll(path)
        break
if not client.available:
    print("没有可用的 steam_api64.dll")
    sys.exit(2)

exports = set(steamapi.load_pe_exports(client.dll_path))
has_clear = "SteamAPI_ISteamUserStats_ClearAchievement" in exports
has_store = "SteamAPI_ISteamUserStats_StoreStats" in exports
print(f"回退链路静态检查: ClearAchievement={has_clear}  StoreStats={has_store}")
if not (has_clear and has_store):
    print("缺少回退所需的导出函数")
    sys.exit(1)

before = client.probe(APPID)["achievements"]
unlocked = [a for a in before if a.unlocked]
print(f"appid={APPID}  总成就 {len(before)}，已解锁 {len(unlocked)}")
if not unlocked:
    print("该游戏没有已解锁成就，跳过写入验证")
    sys.exit(3)

target = unlocked[0]
print(f"\n选用已解锁成就做幂等验证: {target.api_name} / {target.display_name}")
print(f"  写入前 unlocked={target.unlocked} unlock_time={target.unlock_time} "
      f"({target.unlock_time_text})")

data = client.unlock(APPID, [target.api_name])
outcome = data["unlock"]
print(f"\nSetAchievement + StoreStats -> 成功 {len(outcome['ok'])}，"
      f"失败 {len(outcome['failed'])}，提交={outcome['stored']}")

after = data["achievements"]
match = next((a for a in after if a.api_name == target.api_name), None)
ok = bool(outcome["ok"]) and bool(outcome["stored"]) and match is not None
if match:
    print(f"  写入后 unlocked={match.unlocked} unlock_time={match.unlock_time} "
          f"({match.unlock_time_text})")
    same_state = match.unlocked == target.unlocked
    same_time = match.unlock_time == target.unlock_time
    print(f"  状态未变: {same_state}   解锁时间未变: {same_time}")
    ok = ok and same_state and same_time
else:
    print("  未找到该成就")

print(f"\n已解锁总数: {len(unlocked)} -> {sum(1 for a in after if a.unlocked)}")
print("写入路径验证:", "通过（账号状态未发生任何变化）" if ok else "未通过")
sys.exit(0 if ok else 1)
