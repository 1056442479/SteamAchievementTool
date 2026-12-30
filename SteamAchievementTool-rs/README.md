# Steam 成就中枢 · NEXUS HUD v3.0

Windows x64 独立工程。双击 dist 下的 steam-achievement-tool.exe，在可写目录运行。需要 WebView2 Runtime。程序在 EXE 旁创建 NexusData，保存配置、备份和缓存。更新时只替换 EXE，保留 NexusData。原 Python 版数据不自动导入。

## 使用

启动先显示账号快照，随后刷新游戏清单。左下角显示基础扫描耗时，不含窗口初始化、网络和后台风险检查。点击风险检测进度暂停或继续。切换游戏后下一批优先检查当前游戏。刷新游戏库不会批量重探成就。同步探测由用户主动发起。风险等级仅供参考，不能保证操作安全。

中文名优先使用本地信息。缺失时沿用原工程的 Steam 商店查询，每轮最多 24 个 AppID。无需 CDN 加载界面资源。界面支持深浅主题，游戏库使用定高虚拟列表。

## 编译与测试

需要 Rust stable MSVC、Visual Studio C++ 工具、Windows SDK。标准开发者命令提示符下使用 cargo build --release --locked。本机可直接运行以下命令。

    .\cargo-local.cmd build --release --locked
    .\cargo-local.cmd test --release --locked -- --nocapture
    node ui-test.cjs

本机脚本兼容 D 盘 rustup 和 E 盘 Visual Studio。临时 SDK 位于 target 下，执行 cargo clean 会清除。SDK 缺失可运行 prepare-sdk.ps1。使用 cargo-local.cmd 时仅影响该命令的环境。编译输出为 target/release/steam-achievement-tool.exe。

## 验证范围

Rust 测试使用 500 份合成清单，检查修改、增删、缓存损坏与账号隔离。Node 测试以模拟 DOM 检查 5000 条记录的虚拟滚动和搜索。两者不调用真实 Steam 写入。账号成就按账号和 AppID 分开。缓存采用 JSON，清单根据路径、修改时间及大小判断变化。后台风险检查每次刷新重新核对安装目录。未做真实账号写入、存档还原、云端凭据或完整 Python 功能对照测试。

## Steam API 自动发现修复

优先使用 NexusData/runtime 下通过接口校验的 steam_api64.dll。首次运行会先检查各 Steam 库常见的 Unity 路径（游戏目录下的 *_Data/Plugins/x86_64），再从 common 向下搜索最多 7 层。找到兼容文件后复制到工具自己的运行目录，绿色包不分发 Steam DLL。同步探测成功时，底部状态更新为 API64 // READY。

## 存档扫描

存档库按当前所选游戏查找。Unity 游戏优先使用安装目录 *_Data/app.info 中的厂商和产品名定位 LocalLow 下的目录，缺少元数据则按 *_Data 和产品名查找。另从当前账号 remotecache.vdf 中核对 LocalLow 记录，仅纳入本机存在的文件所在目录。发现独立 Saves 等目录时优先使用子目录，不把上级的日志当成存档。界面文件数包含同目录中的设置和备份文件，不代表存档槽位数。扫描不会下载云存档，也不会自动还原或修改存档。
