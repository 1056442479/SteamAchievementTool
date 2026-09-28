# 回归测试报告 — 2026-09-27

范围：**功能/bug、性能、安全、适用性** 四类，全量跑一遍。
环境：Windows 10 (10.0.26200) / Python 3.10.6 (64 位) / 2K@150% 缩放 / Steam 装在 `D:\Steam`。

> 本报告在写完后又有两轮追加：先是「探测中点重新扫描 → 列表全没」这个用户报告的 bug
> （见 §二.0），修它的过程中又顺带查出 `TclError: Item already exists`（见 §二.0b）。
> 两个都补了回归并在最后重跑了全部 9 个套件，**全部 exit 0**。

---

## 一、总览

| 套件 | 覆盖 | 结果 | 用时 |
|---|---|---|---|
| `tests/selftest.py` | 成就链路 / VDF / 探测 / 图像 / 风险 / 本地化 / 缓存 | ✅ 全部通过 | 5.2 s |
| `tests/savetest.py` | 存档发现 / 备份 / 恢复 / 锁定 / 假删除 / 护栏 | ✅ 全部通过 | 0.9 s |
| `tests/featuretest.py` | 本地化名 / 按钮 / 扫描顺序 / 菜单 / 列表 / 图标 | ✅ 通过 | 8.1 s |
| `tests/raretest.py` | 稀有判定 / 缓存 / 筛选 / 金框 / 图标并发 / 熔断 | ✅ 82 项通过 | 2.1 s |
| `tests/sectest.py` | **安全**（Zip Slip / 护栏 / 密钥 / 零泄露） | ✅ 50 项通过 | 0.3 s |
| `tests/perftest.py` | **性能**（热点微基准 + 预算） | ✅ 25 项通过 | 5.6 s |
| `tests/compattest.py` | **适用性**（DPI / 位数 / 离线 / 坏 DLL / 路径） | ✅ 52 项通过 | 0.9 s |
| `tests/guitest.py` | GUI 深度冒烟（真实数据）+ 忙时重扫 / flush 幂等 / Tk 异常收集 | ✅ 通过 | 20 s |
| `tests/guitest_saves.py` | 存档对话框 GUI | ✅ 通过 | 26.6 s |
| `tools/perftest.py` | 端到端：切游戏 / 滚动 | ✅ 有数据 | 3.6 s |

`tests/writetest.py` **按你的要求跳过**（它会调 Steam 写接口，虽然是幂等的）。
其中「回退链路所需的导出函数存在性」做了静态检查：
`ClearAchievement` / `StoreStats` 都在借用的 `steam_api64.dll`（v10.87.46.89）里。

**9 个套件全部退出码 0。**

---

## 二、本轮修掉的真 bug（5 个）

### 0. 「探测中点重新扫描 → 列表数据全没」（功能，用户报的）

`scan_games()` 把「清空列表」写在了 `_run_async()` **之前**：

```python
self.games = []                                   # ← 先清空
self.tree.delete(*self.tree.get_children())
self._run_async(work, self._on_games_scanned)     # ← 忙的时候这里直接 return False
```

`_run_async` 在已有任务运行时（「全部探测成就」）会拒绝，于是
**列表和整棵树已经被清空、扫描又根本没跑起来** —— 界面永久空白，
必须再点一次「重新扫描」才能恢复。

**修法**：给 `_run_async` 加 `on_start` 回调，只在**确认能开始**（已占住 `_busy`）之后
调用一次；清空逻辑移进 `on_start=prepare`。**拒绝的时候一个字节都不动。**
顺带把 `self._cancelled = False` 也移进去：以前调用方在 `_run_async` 之前清零，
于是「忙时被拒绝的调用」会把正在跑的那个任务的取消请求悄悄抹掉。

**验证**：`guitest.py` 新增 5e —— 把 `_busy` 置真后调 `scan_games()`，
断言游戏列表、树行数**一字不变**、弹出了「请稍候」、且取消标记没被抹掉；
`probe_all()` 同样断言。

### 0b. `TclError: Item <appid> already exists`（功能，回归中顺带发现）

`_flush_game_rows()` 是 120 ms 防抖的批量插入，而 `refresh_tree()` 会整棵重建
（内部也把所有游戏插一遍）。两者赛跑时，flush 在 `refresh_tree()` 之后才触发，
就会拿着已经存在的 `iid` 再插一次 → `TclError`，而且异常直接打断整个插入循环。
默认这个异常只往 stderr 打一行，在打包后的无控制台环境里**完全静默**。

**修法**：`refresh_tree()` 取消待触发的 flush；`_flush_game_rows()` 改成幂等
（先 `tree.exists()` 再插）。

**验证**：`guitest.py` 新增 5f（手动制造「定时器已在队列里」的极端情况，硬跑 flush，
断言不抛且行数不变）；并且给 `guitest.py` 装了 **Tk 回调异常收集器** ——
以后任何 Tk 回调里抛的异常都会让套件失败，不会再被忽略。

### 1. Zip Slip —— 恢复备份可以写到任意位置（安全，中危）

`restore_backup` 把 zip 成员名直接拼到目标路径后面：

```python
dest = os.path.join(base_parent, *rel.split("/"))     # rel 来自 zip 成员名
```

正常备份里当然是 `0/TestGame/save.dat`，但**别人给的、或从云端下回来的** zip
完全可以塞一条叫 `0/../../../../Users/x/Desktop/evil.bat` 的成员 —— 越界写文件。
（`guard()` 只校验 meta.json 里声明的目标路径，管不到 zip 里的成员名。）

**修法**：新增 `safe_join()`，先挡 `..` / 绝对路径 / 盘符，再用 `_is_inside()` 复核最终路径，
越界成员计入 `skipped` 跳过。
**验证**：`sectest.py` 第 2 组真造一个恶意 zip 去恢复 —— 4 种越界形式全部被挡，
正常成员照常恢复。

### 2. 盘符根绕过护栏 —— 能把整个盘清空（安全，中危）

`_is_inside()` 原来写的是 `c.startswith(p + os.sep)`，而盘符根 `E:\` 经 `abspath`
之后**自带尾分隔符**，拼出来变成 `E:\\`，永远匹配不上。于是把存档目录设成 `E:\` 时，
护栏判定「在工具目录之外」放行 —— 恢复备份前的 `_clear_dir()` 会把整个盘清空。

**修法**：先判断 `c == p`，再按需补分隔符。
**验证**：`sectest.py` 第 3 组断言「工具目录的父目录（祖先）」必须被拒绝。

### 3. `ProbeClient.available` 不校验 DLL 是否可用（健壮性）

原来只判断 `os.path.isfile(dll_path)`。把 32 位 DLL、或别的同名文件填进来，
`available` 照样是 `True`，直到真正写入时才在子进程里炸掉、报错还看不懂。

**修法**：`set_dll()` 立即解析 PE 导出表校验（结果缓存），`available` 一并看校验结果。
**验证**：`compattest.py` 第 2 组（拒绝 32 位 PE / 不存在的文件 / 目录）；
实测真 DLL 仍然 `available=True`，重复 `set_dll` 只要 2.3 ms。

### 附带修掉的工具缺陷

`tools/perftest.py` 有两个问题，导致它**根本量不出数据**：

1. **用 `update()` 空转等结果** —— App 的 worker 回调用 `root.after(0, ...)`，
   而**从非主线程调 `after()` 只在主线程真正处于 `mainloop()` 时才成立**。
   空转模式下每次投递都抛 `RuntimeError: main thread is not in main loop`，
   被 `_post()` 静默吞掉 → 扫描永远 0 个游戏。
   （实测：`mainloop` 模式 100/100 回调 0.27 s；`update` 模式 0/100 回调直接报错。）
2. **没有总超时、没堵模态框** —— 网络抽风弹 `askretrycancel` 就永久阻塞，实测卡死 18 分钟。

**修法**：改成 `mainloop()` + `after()` 状态机（和 `tools/screenshot.py` 一致），
堵掉所有 `messagebox`，加 240 s 总超时。现在 3.6 s 跑完并给出真实数字。

---

## 三、性能

### 端到端（`tools/perftest.py`，真实 9 个游戏）

| 项 | 实测 |
|---|---|
| 扫描就绪（9 个游戏，含缓存） | 2.0 s |
| 切到新游戏首次渲染（55 行 → 232 画布元素） | 264 ms |
| 切到新游戏首次渲染（52 / 75 行） | 112 / 93 ms |
| **重复点同一个游戏** | **0.0 ms**（短路，不重载） |
| 滚动一帧（20 次平均） | 21.4 ms（≈47 fps） |

### 热点微基准（`tests/perftest.py`，带预算）

| 项 | 实测 | 预算 |
|---|---|---|
| 单张图标端到端（GDI+ 解码+缩放+编码 44px） | 1.7 ms | 6 ms |
| + tk `PhotoImage` 构造 | 2.0 ms | 9 ms |
| 缓存命中 | ~0 ms | 0.05 ms |
| 金色光晕渲染（启动一次）/ 复用 | 0.4 ms / ~0 ms | 30 / 0.05 ms |
| 整屏重绘（**5000 行里只画可见 13 行**） | 10.3 ms | 40 ms |
| 筛选 5000 条（稀有模式最慢） | 1.6 ms | 15 ms |
| 排序 2000 个游戏 | 19.8 ms | 60 ms |
| 60 张图标补齐：串行 → 6 并发 | **5.5x** | ≥3x |
| 冷启动 `import sat.ui` | 303 ms | 3 s |

**关键结论：整屏重绘耗时与总行数无关**（50 / 500 / 5000 行都是 ~10 ms、都只画 13 行），
虚拟列表没有退化。切同一个游戏是 0 ms 短路。

---

## 四、安全

| 检查面 | 结论 |
|---|---|
| Zip Slip | ✅ 已修 + 4 种越界形式有回归 |
| 存档护栏（工具目录/备份目录/祖先/子孙/空路径） | ✅ 全部拒绝（含 `..` 绕回） |
| 密钥存储 | ✅ DPAPI 加密 + 写进 `HKCU\Environment`，**不进任何程序配置文件** |
| 密文内容 | ✅ 不含明文 secret / 不含明文 AK ID / 不是明文 JSON |
| 密文篡改 / 换熵 | ✅ 均解不开；`clear` 后读不到 |
| 脱敏显示 | ✅ `mask()` 不暴露完整密钥，极短值全打码，空值/None 不炸 |
| 零泄露 | ✅ `config.json` / `namecache` / `probe_cache` / `raritycache` 里无密钥字段 |
| `config.json` 键白名单 | ✅ 新键必须登记（逼你想一下「这个值是不是密钥」） |

补充说明（**不是缺陷，但值得知道**）：

* `mask()` 保留首尾 4 字符（`LTAI5tQ****abcd`），是业界常规做法（便于用户辨认是哪个 AK），
  但确实泄露了 8 个字符的信息量。
* `secure.load_secret()` 兼容「用户自己 `setx` 明文 JSON」—— 这时密钥在注册表里是明文的，
  属于用户主动选择，程序默认路径永远是 DPAPI。
* 云服务的报错信息里会带请求 URL。逐个核对过：**阿里云 OSS / 腾讯 COS 的签名在
  `Authorization` 头里**，URL 本身干净；七牛 Kodo 的签名虽在 URL 里，但它重写了
  `put/get/delete/list`，报错信息不带 URL。**没有签名泄露。**

---

## 五、适用性

| 面 | 结论 |
|---|---|
| DPI 缩放 | ✅ 1.0 / 1.25 / 1.5 / 2.0 四档 `px()` 均正整数且单调；1.5 档 44→66；字体（含 bold）可用 |
| 解释器位数 | ✅ 必须是 64 位；32 位在启动时就会弹「需要 64 位 Python」并退出 |
| DLL 位数 | ✅ 附带 DLL PE machine = `0x8664` (x64)；拒绝 32 位 PE / 不存在 / 目录 |
| 离线 | ✅ `is_online()` False；取名字只读缓存；稀有度返回空；图标返回空；熔断可 reset；**都不抛异常** |
| 无 Steam | ✅ `find_steam_root()` 不抛异常（返回空串或路径） |
| 奇怪路径 | ✅ 中文 + 空格 + 77 字符长目录名下：备份 → 改坏 → 恢复全流程通过；只读属性可识别可清除 |
| 绿色包自包含 | ✅ 含 `python.exe` / `pythonw.exe` / `DLLs/_tkinter.pyd` / `tcl/tk8.6`；启动脚本**不含开发机绝对路径**、优先用包内解释器；**不含**本机私有数据（config/namecache/raritycache） |
| 系统 | Windows 10 10.0.26200，NT 10.0；`gdiplus` / `DPAPI` 均可用 |

---

## 六、遗留风险与建议（未改，供你决定）

1. **`_post()` 依赖 `mainloop()`**（见上）—— 目前产品运行方式（`mainloop`）下没问题，
   但任何「在主线程里 `update()` 空转」的新代码都会静默丢回调。
   更稳的做法是改成 `queue.Queue` + 主线程 `after(50, poll)` 轮询。
   本轮已把坑写进 README「测试」一节，并把唯一踩坑的工具修好了。
2. **`tools/perftest.py` 会与正在运行的 App 抢 `probe_cache.json`**
   （两个进程各自持有自己的 `Store` 实例，可能互相覆盖）。
   跑这类脚本前最好先关掉 GUI。
3. **`mask()` 泄露首尾 4 字符** —— 如果在意，可以改成只留尾 4 位。
4. **`writetest.py` 未跑** —— 写入链路只做了导出函数存在性检查。
   想完整验证一次写入可以在你方便时单独跑。
5. **Zip Slip 的根因是「信任 zip 内容」** —— 现在成员名安全了，
   但 `meta.json` 里的 `sources[].path` 仍然只靠 `guard()` 把关
   （已覆盖工具目录/备份目录，但没有禁止 `C:\Windows` 这类系统目录）。
   如果以后支持「导入别人分享的备份」，建议再加一层系统目录黑名单。

---

## 七、怎么复现

```bat
cd E:\SteamAchieveTool
set PYTHONIOENCODING=utf-8

python tests\selftest.py
python tests\savetest.py
python tests\featuretest.py
python tests\raretest.py
python tests\sectest.py
python tests\perftest.py
python tests\compattest.py
python tests\guitest.py 1145350
python tests\guitest_saves.py 1623730
python tools\perftest.py 1145350
```

> `savetest.py` / `sectest.py` / `compattest.py` 会在**工具目录之外**建合成目录
> （默认 `E:\_saveenv`、`E:\_sectest`、`E:\_compattest`），跑完自动清理；
> 放在工具目录里会被被测的安全护栏自己拦下。
