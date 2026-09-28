"""GUI 深度冒烟测试。

所有 UI 操作都通过 after() 回到主线程执行，避免阻塞 Tk 事件循环。
测试期间会接管 messagebox，防止模态弹窗卡住测试。
"""

import os
import sys
import time
import tkinter as tk
from tkinter import messagebox
import traceback
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import rarity, steam, ui  # noqa: E402

# 先取**真实**状态：这套测试要真的探测成就，Steam 没开是跑不出结果的。
# （不先判定的话，就会一路等到「自动探测超时」，看不出真正原因）
STEAM_OK = steam.is_steam_running()
if not STEAM_OK:
    print("=" * 60)
    print("跳过：GUI 深度测试需要 Steam 客户端在运行（要真的读写成就）。")
    print("      先启动 Steam 再跑。不需要 Steam 的套件：")
    print("      accounttest / raretest / sectest / perftest / compattest / savetest")
    print("=" * 60)
    sys.exit(0)

# 自动化测试里不要因为「Steam 没启动」弹模态框把脚本卡住
steam.is_steam_running = lambda: True

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 1145350

errors = []
dialogs = []
sys.excepthook = lambda *exc: errors.append("".join(traceback.format_exception(*exc)))


class FakeBox:
    """记录而不是弹出对话框，避免测试被模态窗口卡住。"""

    def __init__(self, sink, answer=True):
        self.sink = sink
        self.answer = answer

    def showinfo(self, title, message, **kw):
        self.sink.append(("info", title, message))
        return "ok"

    def showwarning(self, title, message, **kw):
        self.sink.append(("warning", title, message))
        return "ok"

    def showerror(self, title, message, **kw):
        self.sink.append(("error", title, message))
        return "ok"

    def askyesno(self, title, message, **kw):
        self.sink.append(("askyesno", title, message))
        return self.answer


fake = FakeBox(dialogs)
for name in ("showinfo", "showwarning", "showerror", "askyesno"):
    setattr(messagebox, name, getattr(fake, name))
ui.messagebox = messagebox

app = ui.App(TOOL)

# 把 Tk 回调里抛出的异常全部收集起来 —— 默认它们只往 stderr 打一行，
# 在无人值守的测试里很容易被忽略（`_flush_game_rows` 撞重复 iid 就是这么漏过去的）。
tk_errors = []
_real_report = app.report_callback_exception


def _report_callback_exception(exc, val, tb):
    text = "".join(traceback.format_exception(exc, val, tb))
    tk_errors.append(text)
    print("!!! Tk 回调异常:\n" + text, flush=True)


app.report_callback_exception = _report_callback_exception


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def wait_until(predicate, timeout=120.0, interval=0.1):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(interval)
    return False


def fail(exc):
    errors.append("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))


def phase1():
    try:
        if not wait_until(lambda: len(app.games) > 0, 60):
            raise RuntimeError("游戏列表未加载")
        # 流式扫描：列表已经有东西了，但信息还在补齐，等扫描结束再断言
        if not wait_until(lambda: not app._busy, 300):
            raise RuntimeError("游戏库扫描没有结束")
        game = next((g for g in app.games if g.appid == TARGET), None)
        if game is None:
            raise RuntimeError(f"未找到 appid {TARGET}")
        print(f"目标游戏: {game.name}")
        if game.risk is not None:
            print(f"风险: {game.risk.level}  VAC={game.risk.vac_protected}")
        else:
            app._ensure_risk(game)
            wait_until(lambda: game.risk is not None, 60)
            print(f"风险: {game.risk.level if game.risk else '未判定'}")

        # 清缓存，验证自动探测
        app.store.cache.pop(str(TARGET), None)
        game.probed = False
        game.achievements = []
        app.tree.selection_set("")
        pump(0.2)
        app.tree.selection_set(str(TARGET))
        if not wait_until(lambda: game.probed, 150):
            raise RuntimeError("自动探测超时")
        print("自动探测已触发")
        pump(1.0)
        app._on_select_game()
        wait_until(lambda: len(app.rows) >= game.total, 40)
        pump(0.8)
        # 扫描是边扫边显示、全部加载完才统一排序，所以要等扫描结束再验证顺序
        if not wait_until(lambda: not app._busy, 300):
            raise RuntimeError("游戏库扫描没有结束")
        pump(0.4)
        phase2(game)
    except Exception as exc:  # noqa: BLE001
        fail(exc)
        app.after(200, app.quit)


def phase2(game):
    try:
        items = game.achievements
        cn = sum(1 for a in items if any("\u4e00" <= c <= "\u9fff" for c in a.display_name))
        with_desc = sum(1 for a in items if a.description)
        with_icon = sum(1 for a in items if a.icon_path and os.path.isfile(a.icon_path))
        print(f"\n成就总数={game.total} 已解锁={game.acquired} 完美={game.perfect}")
        print(f"  中文名={cn}/{game.total}  有描述={with_desc}/{game.total}  有图标={with_icon}/{game.total}")
        print(f"渲染行数={len(app.rows)}")

        # 1) 遮挡 bug 回归：列表里不能再有承载子控件的 window item
        #    （以前是 Canvas + 一堆行 Frame，快速滚动会撕裂、还会压住内容）
        canvas_items = app.canvas.find_all()
        kinds = [app.canvas.type(i) for i in canvas_items]
        windows = kinds.count("window")
        print(f"\ncanvas 元素: {len(kinds)} 个，其中 window={windows}（必须是 0，行都是画出来的）")
        if windows:
            raise RuntimeError(f"canvas 上还有子窗口元素: {kinds}")

        # 2) 列表本身（纯 Canvas 自绘，不再是一堆子控件）
        sample = app.rows[0]
        print(f"列表类型: {type(app.canvas).__name__}  行高={app.canvas.row_h}px  "
              f"可见行数={app.canvas.visible_range()}")
        if not isinstance(app.canvas, ui.AchievementList):
            raise RuntimeError("成就列表不是自绘的 AchievementList")
        # 已解锁与未解锁的成就都能勾选（解锁 + 回退两种用途）
        unlocked_rows = [a for a in app.rows if a.unlocked]
        locked_rows = [a for a in app.rows if not a.unlocked]
        print(f"已解锁行={len(unlocked_rows)}  未解锁行={len(locked_rows)}")

        # 3) 颜色：直接看画出来的行
        drawn = app.canvas.find_all()
        if not drawn:
            raise RuntimeError("列表什么都没画")
        print(f"画布上共 {len(drawn)} 个元素（只画可见行）")

        # 4) 悬浮提示
        print("\n悬浮提示 ->")
        for line in app._row_tooltip(items[0]).splitlines()[:6]:
            print("   " + line)

        # 5) 筛选下拉：四项，默认全部；只改显示范围，不勾选任何成就
        print("\n成就筛选下拉（只筛选，不自动勾选）:")
        app.select_preset("none")
        pump(0.15)
        locked_count = len(locked_rows)
        unlocked_count = len(unlocked_rows)
        print(f"  默认筛选状态 = {app.achievement_filter!r}（应为空 = 全部）")
        if app.achievement_filter:
            raise RuntimeError("默认筛选不是全部")
        if "全部" not in app.btn_select.cget("text"):
            raise RuntimeError(f"默认按钮文案不对: {app.btn_select.cget('text')}")
        app.set_achievement_filter("locked")
        pump(0.5)
        print(f"  选「未解锁」-> 渲染 {len(app.rows)} 行（应等于 {locked_count}）")
        if len(app.rows) != locked_count:
            raise RuntimeError(f"筛选未解锁后行数不对: {len(app.rows)} != {locked_count}")
        selected = sum(1 for a in game.achievements if a.selected)
        print(f"  此时已勾选数量 = {selected}（必须为 0，下拉不负责勾选）")
        if selected != 0:
            raise RuntimeError("筛选下拉不应该自动勾选成就")
        if "未解锁" not in app.btn_select.cget("text"):
            raise RuntimeError(f"按钮文案没反映筛选状态: {app.btn_select.cget('text')}")

        app.set_achievement_filter("unlocked")
        pump(0.5)
        print(f"  切到「已解锁」-> 渲染 {len(app.rows)} 行（应等于 {unlocked_count}）")
        if len(app.rows) != unlocked_count:
            raise RuntimeError(f"筛选已解锁后行数不对: {len(app.rows)} != {unlocked_count}")

        # 「稀有成就」：只看全球解锁率 < 10%，拿没拿到都算
        app.set_achievement_filter("rare")
        pump(0.5)
        expected_rare = [a for a in game.achievements
                         if rarity.is_rare_percent(getattr(a, "percent", None))]
        print(f"  切到「稀有成就」-> 渲染 {len(app.rows)} 行（应等于 {len(expected_rare)}）")
        if len(app.rows) != len(expected_rare):
            raise RuntimeError(f"筛选稀有成就后行数不对: {len(app.rows)} != {len(expected_rare)}")
        if expected_rare and not all(rarity.is_rare_percent(a.percent) for a in app.rows):
            raise RuntimeError("稀有筛选里混进了非稀有成就")
        if "稀有成就" not in app.btn_select.cget("text"):
            raise RuntimeError(f"按钮文案没反映筛选状态: {app.btn_select.cget('text')}")

        app.set_achievement_filter("")           # 选「全部」
        pump(0.5)
        print(f"  选「全部」-> 渲染 {len(app.rows)} 行（应等于 {game.total}）")
        if len(app.rows) != game.total:
            raise RuntimeError("选「全部」后没有恢复完整列表")
        app.select_preset("none")
        pump(0.15)

        # 5e) 「有任务在跑时点重新扫描」不能把列表清空
        #     用户实测：点「全部探测成就」还没结束就点「重新扫描」→ 列表数据全没。
        #     根因是 scan_games() 先把 self.games 和整棵树清空，之后才调 _run_async，
        #     而 _run_async 忙时会直接拒绝 —— 清空了却没重新填，界面永久空白。
        print("\n有任务在跑时点「重新扫描」:")
        before_ids = [g.appid for g in app.games]
        before_rows = len(app.tree.get_children())
        before_count = app.lbl_count.cget("text")
        print(f"  现状: {len(before_ids)} 个游戏 / 树里 {before_rows} 行 / 计数 {before_count}")
        dialogs.clear()
        app._cancelled = True          # 假装有任务正被取消
        app._busy = True               # 假装「全部探测成就」还在跑
        try:
            app.scan_games()
            pump(0.4)
        finally:
            app._busy = False
        after_ids = [g.appid for g in app.games]
        after_rows = len(app.tree.get_children())
        told = dialogs[-1][1] if dialogs else "(无提示)"
        print(f"  点完之后: {len(after_ids)} 个游戏 / 树里 {after_rows} 行   提示: {told}")
        if after_ids != before_ids:
            raise RuntimeError(f"重新扫描被拒绝后列表数据丢了："
                               f"{len(before_ids)} -> {len(after_ids)}")
        if after_rows != before_rows:
            raise RuntimeError(f"重新扫描被拒绝后树被清空了：{before_rows} -> {after_rows}")
        if not dialogs:
            raise RuntimeError("有任务在跑时点重新扫描，应该有「请稍候」提示")
        if not app._cancelled:
            raise RuntimeError("被拒绝的调用把正在跑的任务的取消标记抹掉了")
        app._cancelled = False

        # 忙的时候「全部探测成就」也不该把取消标记抹掉（同样的回归点）
        app._cancelled = True
        app._busy = True
        try:
            app.probe_all()
            pump(0.2)
        finally:
            app._busy = False
        if not app._cancelled:
            raise RuntimeError("忙时调 probe_all 把取消标记抹掉了")
        app._cancelled = False
        print("  忙时调 probe_all 也没动取消标记 ✓")
        pump(0.2)

        # 5f) 残留的 flush 不能撞重复 iid（refresh_tree 之后定时器可能才触发）
        print("\n残留 flush 的幂等性:")
        base_rows = len(app.tree.get_children())
        app._pending_rows_games = [app.games[0]]
        app._flush_job = app.after(120, app._flush_game_rows)
        app.refresh_tree()            # 应当把上面那个定时器取消掉
        pump(0.35)
        if app._flush_job is not None:
            raise RuntimeError("refresh_tree 没有取消掉待触发的 flush 定时器")
        if len(app.tree.get_children()) != base_rows:
            raise RuntimeError("refresh_tree 之后行数变了")
        # 再模拟「定时器已经在队列里、来不及取消」的极端情况：直接硬跑一次
        app._pending_rows_games = [app.games[0]]
        try:
            app._flush_game_rows()
        except tk.TclError as exc:
            raise RuntimeError(f"flush 不幂等，撞了重复 iid：{exc}") from exc
        if len(app.tree.get_children()) != base_rows:
            raise RuntimeError(f"幂等 flush 改变了行数：{base_rows} -> "
                               f"{len(app.tree.get_children())}")
        print(f"  refresh_tree 取消定时器 ✓  重复 flush 不炸且行数不变（{base_rows} 行）✓")

        # 6) 勾选逻辑（直接点画布上的行：点一下选中、再点取消）
        app.select_preset("none")
        pump(0.12)
        y0 = app.canvas.px(8) + 5 - app.canvas.canvasy(0)
        if locked_rows:
            app.canvas._on_click(SimpleNamespace(y=y0))
            print(f"\n点击 1 行 -> {app.lbl_sel.cget('text')}")
            app.canvas._on_click(SimpleNamespace(y=y0))
            print(f"再点一次（取消）-> {app.lbl_sel.cget('text')}")
        if unlocked_rows:
            index = app.rows.index(unlocked_rows[0])
            y = app.canvas.px(8) + index * app.canvas.step() - app.canvas.canvasy(0) + 5
            app.canvas._on_click(SimpleNamespace(y=y))
            print(f"点击一个已解锁行 -> {app.lbl_sel.cget('text')}")
        app.select_preset("none")

        # 7) 按钮文案随选择变化
        app.select_preset("all_locked")
        pump(0.15)
        print(f"解锁按钮文案: {app.btn_unlock.cget('text')!r}")
        app.select_preset("all_unlocked")
        pump(0.15)
        print(f"回退按钮文案: {app.btn_rollback.cget('text')!r}")

        # 7b) 表头全选复选框
        print("\n表头全选复选框:")
        app.select_preset("none")
        pump(0.15)
        app.table_bak = None  # 占位，避免误用
        app.var_select_all.set(True)
        app._on_header_check()
        pump(0.2)
        selected = sum(1 for a in game.achievements if a.selected)
        print(f"  勾选表头 -> 已选 {selected} / 渲染 {len(app.rows)} 行")
        if selected != len(app.rows):
            raise RuntimeError("表头全选没有覆盖全部可见行")
        app.var_select_all.set(False)
        app._on_header_check()
        pump(0.2)
        selected = sum(1 for a in game.achievements if a.selected)
        print(f"  取消表头 -> 已选 {selected}")
        if selected != 0:
            raise RuntimeError("取消表头没有清空选择")

        # 7c) 游戏列表排序：完美优先 → 成就数降序 → 完成度降序
        print("\n游戏列表排序:")
        resorted = ui.sort_games(app.games)
        if [g.appid for g in resorted] != [g.appid for g in app.games]:
            raise RuntimeError("游戏列表顺序不符合 sort_games 规则")
        tools = [g.is_tool for g in app.games]
        if tools != sorted(tools):
            raise RuntimeError("工具类条目没有排在最后")
        probed_games = [g for g in app.games if g.probed and not g.is_tool]
        perfects = [g for g in probed_games if g.perfect]
        others = [g for g in probed_games if not g.perfect]
        print(f"  完美 {len(perfects)} 个：{[(g.display_name, g.total) for g in perfects]}")
        print(f"  未完美 {len(others)} 个："
              f"{[(g.display_name, f'{g.completion:.0%}') for g in others[:4]]}")
        totals = [g.total for g in perfects]
        if totals != sorted(totals, reverse=True):
            raise RuntimeError(f"完美游戏没有按成就数降序：{totals}")
        if perfects and others:
            if app.games.index(perfects[-1]) > app.games.index(others[0]):
                raise RuntimeError("完美游戏没有排在未完美之前")
        percents = [g.completion for g in others]
        if percents != sorted(percents, reverse=True):
            raise RuntimeError(f"未完美游戏没有按完成度降序：{percents}")

        # 7d) 换游戏时筛选与滚动位置要重置
        print("\n换游戏时重置筛选与滚动:")
        app.set_achievement_filter("locked")
        pump(0.3)
        app.canvas.yview_moveto(1.0)
        pump(0.2)
        scroll_before = app.canvas.yview()[0]
        other = next((g for g in app.games if g.appid != game.appid and not g.is_tool), None)
        if other is not None:
            app.tree.selection_set(str(other.appid))
            app._on_select_game()
            pump(0.5)
            print(f"  切换后筛选 = {app.achievement_filter!r}（应为空）")
            if app.achievement_filter:
                raise RuntimeError("切换游戏后筛选没有重置")
            if "全部" not in app.btn_select.cget("text"):
                raise RuntimeError(f"切换后按钮文案不对: {app.btn_select.cget('text')}")
            print(f"  切换后滚动位置 = {app.canvas.yview()[0]:.2f}（应为 0）")
            if app.canvas.yview()[0] > 0.01:
                raise RuntimeError("切换游戏后滚动条没有回到顶部")
            app.tree.selection_set(str(game.appid))
            app._on_select_game()
            pump(0.5)

        # 8) 回退入口存在且不会误触发（未确认时直接返回）
        app.select_preset("none")
        pump(0.1)
        dialogs.clear()
        app.do_rollback()
        pump(0.2)
        told = dialogs[-1][1] if dialogs else "(无提示)"
        print(f"\n未勾选就点回退 -> 提示: {told}")

        # 9) 筛选
        app.var_only_locked.set(True)
        app.render_achievements()
        pump(0.4)
        print(f"（内部）只看未解锁 -> {len(app.rows)} 行")
        app.var_only_locked.set(False)
        app.render_achievements()
        pump(0.3)

        # 10) 多游戏回归：不同游戏必须拿到不同成就
        print("\n多游戏回归:")
        others = [g for g in app.games if g.appid != TARGET and not g.is_tool and not g.probed]
        if not others:
            others = [g for g in app.games if g.appid != TARGET and not g.is_tool]
        if others:
            other = others[0]
            app.tree.selection_set(str(other.appid))
            if not wait_until(lambda: other.probed, 150):
                raise RuntimeError(f"切换到 {other.name} 后未能探测")
            pump(1.0)
            set_a = {a.api_name for a in game.achievements}
            set_b = {a.api_name for a in other.achievements}
            print(f"  {game.name}: {game.total} 个")
            print(f"  {other.name}: {other.total} 个")
            print(f"  集合相同? {set_a == set_b}  (必须为 False)")
            if set_a == set_b:
                raise RuntimeError("多游戏成就集合重复")

        # 11) 完美游戏缓存：全部探测时应跳过已全成就的游戏
        print("\n全成就缓存策略:")
        app.select_preset("none")
        for g in app.games:
            if g.probed and g.perfect:
                print(f"  {g.name} 已全成就 ✔，probe_all 会跳过它")
        before = app._busy
        print(f"  _schedule_auto_probe 对已探测游戏不排程: ", end="")
        app._schedule_auto_probe(game)
        print(app._auto_probe_job is None)

        # 扫描期间点中一个还没探测的游戏，这次点击不能被「忙」丢掉，
        # 而应该等扫描结束后自动补探测（流式扫描时列表已经可以点）
        was_probed, was_current = game.probed, app.current
        game.probed, app.current = False, game
        app._busy = True
        app._auto_probe_now()
        retried = app._auto_probe_job is not None
        if retried:
            app.after_cancel(app._auto_probe_job)
            app._auto_probe_job = None
        game.probed, app.current = was_probed, was_current
        app._busy = before
        print(f"  忙碌时选中未探测游戏会重排探测: {retried}")
        if not retried:
            raise RuntimeError("扫描期间的选中被丢掉了，探测不会补做")

        # 14) 界面细节回归
        print("\n界面细节回归:")
        # 下拉菜单现在也是自绘的（原生 tk.Menu 会带一圈浅色边框）
        captured = {}
        original_popup = ui.widgets.PopupMenu.popup
        ui.widgets.PopupMenu.popup = lambda self, x, y: captured.setdefault("menu", self)
        try:
            app.open_filter_menu()
        finally:
            ui.widgets.PopupMenu.popup = original_popup
        menu = captured.get("menu")
        if menu is None:
            raise RuntimeError("成就筛选没有弹出下拉菜单")
        labels = [item.get("label") for item in menu.items]
        print(f"  选择成就下拉项: {labels}")
        if labels != ["全部", "未解锁", "已解锁", "稀有成就"]:
            raise RuntimeError(f"下拉项不符合预期：{labels}")
        menu.close()

        # 列表是纯 Canvas：只能有一条 <Motion> 绑定（hover 高亮），没有额外的悬浮提示
        script = app.canvas.bind("<Motion>")
        lines = [ln for ln in (script or "").split("\n") if ln.strip()]
        print(f"  成就列表 <Motion> 绑定条数: {len(lines)}（应为 1，只保留 hover 高亮）")
        if len(lines) != 1:
            raise RuntimeError(f"成就列表挂着额外的悬浮提示：{script!r}")

        icon = getattr(app, "_icon_path", "")
        print(f"  窗口图标: {icon or '(未设置)'}")
        if not icon:
            raise RuntimeError("窗口图标未设置")
        if not os.path.isfile(icon):
            raise RuntimeError(f"图标文件不存在: {icon}")
        with open(icon, "rb") as fh:
            head = fh.read(6)
        if head[:4] != b"\x00\x00\x01\x00":
            raise RuntimeError("不是有效的 ICO 文件")
        print(f"  ICO 有效，含 {int.from_bytes(head[4:6], 'little')} 个尺寸")

        # 进度条动画必须真的跑到目标值（曾经因为 after 回调里用 _anim_job
        # 当重入判据，动画走一步就停住，进度条看着「没效果」）
        probe = ui.widgets.ProgressBar(app, height=8, show_text=False)
        probe.pack()
        pump(0.1)
        probe.set(60)
        pump(1.2)
        print(f"  进度条 0 -> 60 动画结果: {probe._value:.1f}")
        if abs(probe._value - 60) > 0.6:
            raise RuntimeError(f"进度条动画没有跑到目标值：{probe._value}")
        probe.set(0)
        pump(1.2)
        if probe._value > 0.6:
            raise RuntimeError(f"进度条没有回到 0：{probe._value}")
        probe.destroy()
        print("  进度条动画正常（0 → 60 → 0）")

        def find_buttons(w, out):
            # 按钮现在都是自绘的 widgets.RoundedButton（Canvas 子类）
            for child in w.winfo_children():
                if isinstance(child, (tk.Button, ui.widgets.RoundedButton)):
                    try:
                        out.add(child.cget("text"))
                    except tk.TclError:
                        pass
                find_buttons(child, out)
            return out

        toolbar_buttons = find_buttons(app, set())
        if not any("存档管理" in text for text in toolbar_buttons):
            raise RuntimeError(f"详情页缺少「存档管理」按钮：{sorted(toolbar_buttons)}")
        if any("重检风险" in text for text in toolbar_buttons):
            raise RuntimeError("「重检风险」按钮应该已被移除")
        print(f"  主界面按钮: {sorted(toolbar_buttons)}")
        print("  「存档管理」按钮存在，且已移除「重检风险」")

        # 「只看未解锁」复选框应该已经去掉（改由下拉筛选）
        checkbuttons = []

        def find_checks(w):
            for child in w.winfo_children():
                if isinstance(child, tk.Checkbutton):
                    checkbuttons.append(child.cget("text"))
                find_checks(child)

        find_checks(app)
        print(f"  原生复选框: {checkbuttons}（不应再出现「只看未解锁」）")
        if any("只看" in text for text in checkbuttons):
            raise RuntimeError("「只看未解锁」按钮应该已经去掉")

        risk_bindings = app.lbl_risk.bind("<Enter>")
        risk_lines = [ln for ln in (risk_bindings or "").split("\n") if ln.strip()]
        print(f"  风险徽章 <Enter> 绑定条数: {len(risk_lines)}（应为 0，不再挂悬浮提示）")
        if risk_lines:
            raise RuntimeError("风险徽章上仍挂着悬浮提示")

        print(f"  DPI 缩放: {app.dpi_text}   基础字号: {app.base_font_px}px")
        if app.base_font_px < 11:
            raise RuntimeError("基础字号过小，没有跟随系统")

        # 15) 风险说明
        print("\n风险说明对话框:")
        existing = set(app.winfo_children())
        app.show_risk_help()
        pump(0.6)
        new = [w for w in app.winfo_children() if w not in existing and isinstance(w, tk.Toplevel)]
        if new:
            bodies = [w for w in new[0].winfo_children() if isinstance(w, tk.Text)]
            if bodies:
                content = bodies[0].get("1.0", "end")
                print(f"  打开成功，{len(content)} 字符；含 VAC 结论="
                      f"{'VAC 不会因为解锁成就而封禁' in content}；含回退说明="
                      f"{'关于「回退」' in content}")
            new[0].destroy()
        pump(0.2)

        # 13) 手动添加对话框：选目录后应能识别 AppID
        print("\n手动添加对话框:")
        existing = set(app.winfo_children())
        app.open_manual_dialog()
        pump(0.5)
        new = [w for w in app.winfo_children() if w not in existing and isinstance(w, tk.Toplevel)]
        if new:
            dlg = new[0]
            entries = []

            def collect(w):
                for child in w.winfo_children():
                    if isinstance(child, tk.Entry):
                        entries.append(child)
                    collect(child)

            collect(dlg)
            print(f"  打开成功，输入框 {len(entries)} 个")
            if len(entries) >= 2:
                entries[1].delete(0, "end")
                # 用**本机真实装了的游戏**来测「从目录推断 AppID」。
                # 别硬编码作者机器的路径 —— 换台机器就全是空字符串。
                samples = [g for g in app.games
                           if not g.is_tool and g.install_path
                           and os.path.isdir(g.install_path)][:2]
                for game in samples:
                    var = tk.StringVar()
                    app._fill_appid(var, game.install_path, tk.Label(dlg, text=""))
                    got = var.get()
                    print(f"  用「{game.display_name}」安装目录 -> AppID = {got!r} "
                          f"(期望 {game.appid})")
                    if got != str(game.appid):
                        raise RuntimeError(
                            f"从安装目录推断 AppID 不对: {got!r} != {game.appid}")

                # 再往下钻几层：很多游戏的 exe 埋在 Binaries/Win64 之类的地方，
                # 只搜 3 层，免得在大游戏目录上走太久
                if samples:
                    deep = None
                    base = samples[0].install_path
                    base_depth = base.rstrip("\\/").count(os.sep)
                    for root, dirs, files in os.walk(base):
                        depth = root.rstrip("\\/").count(os.sep) - base_depth
                        if depth >= 3:
                            dirs[:] = []
                            continue
                        # 要**比根目录更深**的那一层，否则退化成又测了一遍根目录。
                        # exe 或 dll 都算：很多游戏的可执行文件其实是埋在
                        # xxx_Data\Plugins\x86_64 这种目录里的 dll
                        if depth >= 1 and any(
                                f.lower().endswith((".exe", ".dll")) for f in files):
                            deep = root
                            break
                    if deep:
                        var2 = tk.StringVar()
                        app._fill_appid(var2, deep, tk.Label(dlg, text=""))
                        print(f"  用深层子目录 {os.path.relpath(deep, base)!r} -> "
                              f"AppID = {var2.get()!r} (期望 {samples[0].appid})")
                        if var2.get() != str(samples[0].appid):
                            raise RuntimeError(
                                f"从深层子目录推断 AppID 不对: {var2.get()!r}")
                if not samples:
                    print("  （本机没有可用的安装目录样本，跳过目录识别）")
            dlg.destroy()
        else:
            print("  !! 未能打开")
        pump(0.2)
    except Exception as exc:  # noqa: BLE001
        fail(exc)
    finally:
        app.after(500, app.quit)


app.after(300, phase1)
app.mainloop()
print("\n---- GUI 深度测试结果 ----")
for text in tk_errors:
    errors.append("Tk 回调里抛了异常（不应该出现）：\n" + text)
if errors:
    for e in errors:
        print(e)
    sys.exit(1)
print("GUI 深度测试通过")
