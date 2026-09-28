"""存档管理对话框的 GUI 测试。

覆盖：只读源列表、web 后台式表格（列顺序 / 表头全选 / 排序）、新建备份、
锁定保护、假删除与回收站还原、备注编辑、完整性校验、备份目录自定义。
"""

import os
import shutil
import sys
import time
import tkinter as tk
from tkinter import messagebox
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import saves as savemod, ui, ui_saves  # noqa: E402
from sat import widgets as ui_widgets  # noqa: E402

# 自动化测试里不要因为「Steam 没启动」弹模态框把脚本卡住
ui.steam.is_steam_running = lambda: True

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 1623730   # 默认 Palworld

errors = []
dialogs = []
sys.excepthook = lambda *exc: errors.append("".join(traceback.format_exception(*exc)))


class FakeBox:
    def __init__(self, sink):
        self.sink = sink

    def showinfo(self, title, message, **kw):
        self.sink.append(("info", title, message)); return "ok"

    def showwarning(self, title, message, **kw):
        self.sink.append(("warning", title, message)); return "ok"

    def showerror(self, title, message, **kw):
        self.sink.append(("error", title, message)); return "ok"

    def askyesno(self, title, message, **kw):
        self.sink.append(("askyesno", title, message)); return True

    def askyesnocancel(self, title, message, **kw):
        self.sink.append(("askyesnocancel", title, message)); return True


fake = FakeBox(dialogs)
for name in ("showinfo", "showwarning", "showerror", "askyesno", "askyesnocancel"):
    setattr(messagebox, name, getattr(fake, name))
ui.messagebox = messagebox
ui_saves.messagebox = messagebox

NOTE = {"value": "GUI 测试备份"}
ui_saves.simpledialog.askstring = lambda *a, **k: NOTE["value"]

app = ui.App(TOOL)


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def wait_until(pred, timeout=150.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if pred():
            return True
        time.sleep(0.1)
    return False


def check(name, cond, extra=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        errors.append(name)


def select_all(table):
    table.set_all_checked(True)
    pump(0.15)


def phase1():
    try:
        if not wait_until(lambda: len(app.games) > 0, 60):
            raise RuntimeError("游戏列表未加载")
        # 流式扫描：列表里可能还没有目标游戏，等扫描结束（顺序也才定下来）
        if not wait_until(lambda: not app._busy, 300):
            raise RuntimeError("游戏库扫描没有结束")
        game = next((g for g in app.games if g.appid == TARGET), None)
        if game is None:
            raise RuntimeError(f"未找到 appid {TARGET}")
        print(f"目标游戏: {game.name} (appid={game.appid})")
        app.tree.selection_set(str(game.appid))
        app._on_select_game()
        pump(0.5)

        app.open_save_manager()
        pump(0.8)
        dlg = app._save_dialog
        if dlg is None or not dlg.winfo_exists():
            raise RuntimeError("对话框未打开")
        # 清掉上次运行可能残留的备份，保证断言从干净状态开始
        for stale in dlg.manager.list_backups(TARGET, include_deleted=True):
            dlg.manager.purge_forever([stale])
        if not wait_until(lambda: not app._busy and dlg.locations, 120):
            raise RuntimeError("扫描超时")
        dlg.reload()
        pump(0.6)
        print(f"标题: {dlg.title()}")
        for loc in dlg.locations:
            print(f"  存档位置 [{loc.kind}] {loc.path}  {loc.file_count} 文件 · {loc.size_text}")

        # ---- 1. 源列表只读 ----
        print("\n1) 原始存档列表应为只读")
        texts = set()
        collect_buttons(dlg.table_loc, texts)
        check("源列表没有任何行内操作按钮", not texts, str(sorted(texts)))
        check("源列表没有复选框", dlg.table_loc.header_check is None)

        # ---- 2. 表格结构与列顺序 ----
        print("\n2) 备份表格结构")
        keys = [c.key for c in dlg.table_bak.columns]
        print(f"  列顺序: {keys}")
        expected = ["name", "created", "size", "files", "note", "verify", "__actions__"]
        check("列顺序符合要求", keys == expected, str(keys))
        check("表头有全选复选框", dlg.table_bak.header_check is not None)
        check("默认按备份时间升序", dlg.sort_key == "created" and not dlg.sort_reverse)

        # ---- 3. 新建备份 ----
        print("\n3) 新建备份")
        dlg.create_backup()
        if not wait_until(lambda: not app._busy and any(
                not b.deleted for b in dlg.backups), 240):
            raise RuntimeError("备份超时")
        pump(0.6)
        live = [b for b in dlg.backups if not b.deleted]
        check("备份已生成", len(live) == 1, f"{len(live)} 份")
        backup = live[0]
        print(f"  {backup.name}  {backup.created_text}  {backup.size_text}  "
              f"{backup.file_count} 文件  备注={backup.note!r}")
        check("备注已写入", backup.note == NOTE["value"], backup.note)
        check("文件名是游戏本地化名 + 时间戳",
              backup.name.startswith(game.display_name), backup.name)

        rows = dlg.table_bak.widgets
        check("表格渲染出 1 行", len(rows) == 1, str(len(rows)))

        # ---- 4. 表头全选 ----
        print("\n4) 表头复选框全选 / 全不选")
        dlg.table_bak.header_check.var.set(True)
        dlg.table_bak._on_header_check()
        pump(0.2)
        check("勾表头 = 全选", len(dlg.table_bak.selected_keys()) == 1,
              str(dlg.table_bak.selected_keys()))
        dlg.table_bak.header_check.var.set(False)
        dlg.table_bak._on_header_check()
        pump(0.2)
        check("取消表头 = 全不选", len(dlg.table_bak.selected_keys()) == 0)

        # ---- 5. 排序 ----
        print("\n5) 点击表头排序")
        dlg.table_bak.toggle_sort("created")
        pump(0.3)
        check("再点一次变为降序", dlg.sort_reverse, f"reverse={dlg.sort_reverse}")
        dlg.table_bak.toggle_sort("name")
        pump(0.3)
        check("切换到文件名排序", dlg.sort_key == "name" and not dlg.sort_reverse,
              f"{dlg.sort_key}/{dlg.sort_reverse}")
        dlg.table_bak.toggle_sort("created")
        pump(0.3)
        check("切回时间且默认升序", dlg.sort_key == "created" and not dlg.sort_reverse)

        # ---- 6. 校验 ----
        print("\n6) 完整性校验")
        dlg.manager.verify_backup(backup)
        pump(0.2)
        check("校验结果为完好", backup.verify_status == "ok",
              f"{backup.verify_status} {backup.verify_detail}")
        check("校验文案正确", backup.verify_text == "完好", backup.verify_text)

        # ---- 7. 锁定保护 ----
        print("\n7) 锁定后禁止删除 / 改备注")
        select_all(dlg.table_bak)
        dlg.batch_lock()
        pump(0.4)
        backup = [b for b in dlg.backups if not b.deleted][0]
        check("备份已锁定", backup.locked)
        dialogs.clear()
        dlg.soft_delete([backup])
        pump(0.4)
        check("锁定后删除被拒绝", any(not b.deleted for b in dlg.backups)
              and bool(dialogs), str([d[1] for d in dialogs]))
        try:
            dlg.manager.set_note(backup, "偷改")
            note_blocked = False
        except savemod.SaveError:
            note_blocked = True
        check("锁定后无法改备注", note_blocked)

        select_all(dlg.table_bak)
        dlg.batch_unlock()
        pump(0.4)
        backup = [b for b in dlg.backups if not b.deleted][0]
        check("解锁成功", not backup.locked)

        # ---- 8. 备注编辑 ----
        print("\n8) 编辑备注")
        NOTE["value"] = "改过的备注"
        dlg.edit_note_for(backup)
        pump(0.4)
        backup = [b for b in dlg.backups if not b.deleted][0]
        check("备注已更新", backup.note == "改过的备注", backup.note)

        # ---- 9. 假删除 -> 回收站 -> 还原 ----
        print("\n9) 假删除与回收站")
        dlg.soft_delete([backup])
        pump(0.5)
        live = [b for b in dlg.backups if not b.deleted]
        trashed = [b for b in dlg.backups if b.deleted]
        check("从列表隐藏", not live, f"{len(live)} 份")
        check("进入回收站", len(trashed) == 1, f"{len(trashed)} 份")
        check("删除按钮文案变为显示回收站", "回收站" in dlg.btn_trash.cget("text"),
              dlg.btn_trash.cget("text"))
        dlg.toggle_trash()
        pump(0.4)
        check("回收站视图有内容", len(dlg.table_bak.widgets) == 1)
        trash_actions = [b.text for b in dlg.table_bak.rows[0]["actions"]]
        check("回收站行内按钮是 还原/校验/彻底删除",
              trash_actions == ["还原", "校验", "彻底删除"], str(trash_actions))
        check("回收站有批量还原按钮", dlg.btn_batch_restore.winfo_ismapped())
        select_all(dlg.table_bak)
        dlg.batch_restore()
        pump(0.6)
        check("还原后回到备份列表",
              any(not b.deleted for b in dlg.backups), str(len(dlg.backups)))
        check("回收站已空", not any(b.deleted for b in dlg.backups))
        dlg.toggle_trash()
        pump(0.3)

        # ---- 10. 行内按钮 ----
        print("\n10) 行内操作按钮")
        actions = [b.text for b in dlg.table_bak.rows[0]["actions"]]
        check("普通行按钮是 恢复/校验/锁定/删除",
              actions == ["恢复", "校验", "锁定", "删除"], str(actions))
        check("按钮在最后一列", keys[-1] == "__actions__")

        dlg.table_bak.rows[0]["actions"][1].command()
        pump(0.8)
        check("行内「校验」按钮可用",
              dlg.manager.list_backups(TARGET)[0].verify_status in ("ok", "corrupt", "missing"),
              dlg.manager.list_backups(TARGET)[0].verify_status)

        # 恢复来源高亮
        print("\n10b) 恢复来源高亮")
        dlg.app.store.set_last_restore(TARGET, dlg.manager.list_backups(TARGET)[0].name)
        dlg._fill_backups()
        pump(0.3)
        entry = dlg.table_bak.widgets[0]          # 控件层
        data = dlg.table_bak.rows[0]              # 数据层
        print(f"  上一次恢复的备份行背景 = {entry['line'].cget('bg')}，"
              f"名称 = {data['cells']['name']!r}")
        check("被用作恢复来源的备份被高亮",
              entry["line"].cget("bg") == ui.C["accent_dark"], entry["line"].cget("bg"))
        check("名称前有 ★ 标记", "★" in data["cells"]["name"], data["cells"]["name"])
        dlg.app.store.set_last_restore(TARGET, "")
        dlg._fill_backups()
        pump(0.2)

        # 字体跟随系统
        print(f"\n10c) 字号: 主界面基准 {app.base_font_px}px, "
              f"存档表行高 {dlg.row_height}px, 表体字体 {dlg.f_body}")
        check("存档对话框沿用主界面字号", dlg.f_body == app.f_body,
              f"{dlg.f_body} vs {app.f_body}")
        check("行高随字号放大", dlg.row_height > app.base_font_px, str(dlg.row_height))

        # ---- 11. 备份目录 ----
        print("\n11) 自定义备份目录")
        old_root = dlg.manager.backup_root
        new_root = os.path.join(TOOL, "_guitest_backups")
        os.makedirs(new_root, exist_ok=True)
        dlg.manager.change_backup_root(new_root, move=True)
        app.store.set("backup_root", dlg.manager.backup_root)
        app.store.save_config()
        dlg._fill_backups()
        pump(0.3)
        check("标签同步更新",
              os.path.normcase(dlg.lbl_backup_root.cget("text")) == os.path.normcase(new_root),
              dlg.lbl_backup_root.cget("text"))
        check("备份已迁移", os.path.isdir(os.path.join(new_root, str(TARGET))))
        check("配置已保存", app.store.get("backup_root") == new_root)

        # 清理
        for b in dlg.manager.list_backups(TARGET, include_deleted=True):
            dlg.manager.purge_forever([b])
        dlg.manager.change_backup_root(old_root, move=False)
        app.store.set("backup_root", "")
        app.store.save_config()
        shutil.rmtree(new_root, ignore_errors=True)
        print("  已恢复默认备份目录并清理测试备份")

        # ---- 12. 换游戏重建 ----
        print("\n12) 换游戏后重建对话框")
        other = next((g for g in app.games if g.appid != TARGET and not g.is_tool), None)
        if other:
            app.tree.selection_set(str(other.appid))
            app._on_select_game()
            pump(0.5)
            app.open_save_manager()
            pump(0.6)
            dlg2 = app._save_dialog
            check("旧对话框已销毁", not dlg.winfo_exists())
            check("新对话框对应新游戏", dlg2.game_appid == other.appid,
                  f"{dlg2.game_appid} vs {other.appid}")
            dlg2.destroy()
        pump(0.3)

        print("\n13) 主界面按钮")
        check("主界面没有「重检风险」按钮", "重检风险" not in all_button_texts(app))
        check("详情页有「存档管理」按钮", "存档管理" in all_button_texts(app))
        check("详情页有「重新探测」按钮", "重新探测" in all_button_texts(app))

        # 14) 主界面在扫描时，存档操作不能被静默丢掉
        #     （流式扫描时列表已经能点，用户完全可能这时打开存档管理）
        print("\n14) 主界面忙碌时存档操作仍要执行")
        app.tree.selection_set(str(TARGET))
        app._on_select_game()
        pump(0.5)
        app.open_save_manager()
        pump(0.8)
        dlg3 = app._save_dialog
        if dlg3 is not None and dlg3.winfo_exists():
            dlg3.locations = []
            app._busy = True          # 假装游戏库还在扫描
            try:
                dlg3.reload()
                if wait_until(lambda: dlg3.locations, 120):
                    check("扫描期间打开存档管理也能列出存档", True,
                          f"{len(dlg3.locations)} 处")
                else:
                    check("扫描期间打开存档管理也能列出存档", False, "locations 一直为空")
            finally:
                app._busy = False
            dlg3.destroy()
        else:
            check("扫描期间打开存档管理也能列出存档", False, "对话框没打开")
        pump(0.3)
    except Exception as exc:  # noqa: BLE001
        errors.append(traceback.format_exc())
    finally:
        app.after(400, app.quit)


def collect_buttons(widget, out: set):
    # 按钮现在都是自绘的 widgets.RoundedButton（Canvas 子类），
    # 顺带把普通 tk.Button 也收进来，避免漏检。
    for child in widget.winfo_children():
        if isinstance(child, (tk.Button, ui_widgets.RoundedButton)):
            try:
                out.add(child.cget("text"))
            except tk.TclError:
                pass
        collect_buttons(child, out)
    return out


def all_button_texts(root) -> set:
    return collect_buttons(root, set())


app.after(300, phase1)
app.mainloop()
print("\n---- 存档管理 GUI 测试结果 ----")
if errors:
    for e in errors:
        print(e)
    sys.exit(1)
print("存档管理 GUI 测试通过")
