"""存档管理对话框。

设计要点（按需求约定）
----------------------
* **原始存档只读**：上面那张表只做展示，没有任何增删改锁入口；
  唯一的写操作是"从备份恢复"，也就是一次存档替换。
* **备份历史是主操作区**：仿 web 后台的表格——表头一个复选框全选/全不选，
  每行行首有复选框，最后一列放行内操作按钮（恢复 / 锁定 / 删除）。
* **删除是假删除**：移入回收站、列表隐藏、保留 7 天，随时可还原，过期才彻底清除。
* **锁定**：锁定的备份不能删除、不能改备注，必须先解锁。
"""

from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Dict, List, Optional

from . import saves as savemod
from . import widgets
from .ui import C, pick_font

KIND_LABEL = {
    "steamcloud": "Steam 云存档",
    "documents": "文档",
    "my_games": "文档\\My Games",
    "saved_games": "已保存的游戏",
    "localappdata": "AppData\\Local",
    "appdata": "AppData\\Roaming",
    "locallow": "AppData\\LocalLow",
    "installdir": "游戏目录",
    "custom": "自定义路径",
}

SORT_FIELDS = {
    "name": lambda b: b.name.lower(),
    "created": lambda b: b.created,
    "size": lambda b: b.total_size,
    "files": lambda b: b.file_count,
    "note": lambda b: (b.note or "").lower(),
}


class SaveDialog(tk.Toplevel):
    def __init__(self, app, game):
        super().__init__(app)
        self.app = app
        self.game = game
        self.game_appid = game.appid

        configured = app.store.get("backup_root") or ""
        self.manager = savemod.SaveManager(app.tool_root, backup_root=configured)
        self.locations: List[savemod.SaveLocation] = []
        self.backups: List[savemod.BackupInfo] = []
        self.show_trash = False
        self.sort_key = "created"      # 默认按备份时间
        self.sort_reverse = False      # 默认从小到大
        self._task = False             # 本窗口自己的忙碌标记（不共用主界面的锁）

        self.title(f"存档管理 — {game.display_name}（AppID {game.appid}）")
        self.configure(bg=C["bg"])
        self.transient(app)
        # 高度不能超过主界面：先看主窗口多高，再留一点边距
        self.update_idletasks()
        main_h = self.app.winfo_height() or self.app.px(900)
        screen_h = self.winfo_screenheight()
        limit = min(main_h - self.app.px(36), screen_h - self.app.px(80))
        height = max(self.app.px(520), min(self.app.px(900), limit))
        self.app.center_on_parent(self, self.app.px(1180), height)
        self.minsize(self.app.px(980), min(self.app.px(600), height))
        icon = os.path.join(getattr(app, "resource_root", app.tool_root), "assets", "icon.ico")
        if os.path.isfile(icon):
            try:
                self.iconbitmap(icon)
            except tk.TclError:
                pass

        p = self.app.px
        # 字体直接沿用主界面（主界面已按系统 UI 字号 + DPI 推导过），
        # 不再自己定一套更小的字号。
        self.f_title = self.app.f_title
        self.f_h2 = self.app.f_h2
        self.f_body = self.app.f_body
        self.f_small = self.app.f_small
        self.f_tiny = self.app.f_tiny
        self.row_height = max(p(34), int(self.app.base_font_px * 2.3))

        self._build()
        self.after(80, self.reload)

    # -- 构建 --------------------------------------------------------------

    def _btn(self, parent, text, command, kind="normal", font=None):
        return self.app._button(parent, text, command, kind, font=font or self.f_body)

    def _build(self):
        p = self.app.px
        # 底部先钉住，避免被上面的表格挤出窗口
        footer = tk.Frame(self, bg=C["panel"])
        footer.pack(side="bottom", fill="x", padx=p(16), pady=(p(8), p(14)))
        self.lbl_status = tk.Label(footer, text="就绪", bg=C["panel"], fg=C["muted"],
                                   font=self.f_small, anchor="w")
        self.lbl_status.pack(side="left")
        self._btn(footer, "关闭", self.destroy, "ghost").pack(side="right")
        self._btn(footer, "云备份…", self.open_cloud, "primary",
                  font=self.f_small).pack(side="right", padx=p(8))
        self._btn(footer, "云备份设置…", self.open_cloud_settings, "ghost",
                  font=self.f_small).pack(side="right")
        self.progress = ttk.Progressbar(footer, mode="determinate", maximum=100,
                                        style="Slim.Horizontal.TProgressbar", length=p(200))
        self.progress.pack(side="right", padx=p(12))

        # ---- 页头 ----
        header = tk.Frame(self, bg=C["panel"])
        header.pack(side="top", fill="x", padx=p(16), pady=(p(14), p(6)))
        tk.Label(header, text=f"存档管理 · {self.game.display_name}", bg=C["panel"], fg=C["text"],
                 font=self.f_title).pack(side="left")
        tk.Label(header, text=f"AppID {self.game.appid}", bg=C["panel"], fg=C["muted"],
                 font=self.f_small).pack(side="left", padx=p(12))

        # ---- 备份目录 ----
        root_row = tk.Frame(self, bg=C["panel2"])
        root_row.pack(side="top", fill="x", padx=p(16), pady=(0, p(10)))
        tk.Label(root_row, text="备份目录", bg=C["panel2"], fg=C["muted"],
                 font=self.f_small, padx=p(10)).pack(side="left")
        self.lbl_backup_root = tk.Label(root_row, text=self.manager.backup_root, bg=C["panel2"],
                                        fg=C["text"], font=self.f_small, anchor="w")
        self.lbl_backup_root.pack(side="left", fill="x", expand=True)
        self._btn(root_row, "打开", self.open_backup_dir, "ghost",
                  font=self.f_small).pack(side="right", padx=(0, p(10)))
        self._btn(root_row, "更改…", self.change_backup_root, "ghost",
                  font=self.f_small).pack(side="right", padx=(0, p(6)))

        # ---- 原始存档（只读）----
        sec1 = tk.Frame(self, bg=C["bg"])
        sec1.pack(side="top", fill="x", padx=p(16), pady=(0, p(4)))
        tk.Label(sec1, text="原始存档位置", bg=C["bg"], fg=C["text"],
                 font=self.f_h2).pack(side="left")
        tk.Label(sec1, text="只读展示 · 本工具不会修改或删除原始存档",
                 bg=C["bg"], fg=C["muted"], font=self.f_tiny).pack(side="left", padx=p(10))

        row1 = tk.Frame(self, bg=C["bg"])
        row1.pack(side="top", fill="x", padx=p(16), pady=(0, p(6)))
        self._btn(row1, "重新扫描", self.reload, "primary", font=self.f_small).pack(side="left")
        self._btn(row1, "添加存档路径…", self.add_custom, "ghost",
                  font=self.f_small).pack(side="left", padx=p(6))
        self._btn(row1, "打开所在目录", self.open_location, "ghost",
                  font=self.f_small).pack(side="left", padx=p(6))
        self.lbl_loc_count = tk.Label(row1, text="", bg=C["bg"], fg=C["muted"],
                                      font=self.f_small)
        self.lbl_loc_count.pack(side="right")

        self.table_loc = widgets.DataTable(
            self,
            columns=[
                widgets.Column("kind", "来源", p(150)),
                widgets.Column("path", "路径", p(420), stretch=True),
                widgets.Column("size", "大小", p(90), anchor="e"),
                widgets.Column("files", "文件数", p(80), anchor="e"),
                widgets.Column("mtime", "最近修改", p(150), anchor="center"),
            ],
            bg=C["panel"], header_bg=C["panel2"], border=C["border"], text_color=C["text"],
            muted=C["muted"], sel_bg=C["sel"], row_height=self.row_height, visible_rows=4,
            checkable=False, font=self.f_body, small_font=self.f_small,
        )
        self.table_loc.pack(side="top", fill="x", padx=p(16))

        # ---- 备份历史 ----
        sec2 = tk.Frame(self, bg=C["bg"])
        sec2.pack(side="top", fill="x", padx=p(16), pady=(p(14), p(4)))
        self.lbl_bak_title = tk.Label(sec2, text="备份历史", bg=C["bg"], fg=C["text"],
                                      font=self.f_h2)
        self.lbl_bak_title.pack(side="left")
        self.lbl_bak_count = tk.Label(sec2, text="", bg=C["bg"], fg=C["muted"],
                                      font=self.f_small)
        self.lbl_bak_count.pack(side="left", padx=p(10))
        tk.Label(sec2, text="删除 = 移入回收站，保留 7 天且可还原",
                 bg=C["bg"], fg=C["dim"], font=self.f_tiny).pack(side="left", padx=p(6))

        self.btn_trash = self._btn(sec2, "显示回收站", self.toggle_trash, "ghost",
                                   font=self.f_small)
        self.btn_trash.pack(side="right")
        self._btn(sec2, "校验选中", self.verify_selected, "ghost",
                  font=self.f_small).pack(side="right", padx=p(6))
        self._btn(sec2, "编辑备注", self.edit_note, "ghost",
                  font=self.f_small).pack(side="right", padx=p(6))
        self.btn_new_backup = self._btn(sec2, "新建备份", self.create_backup, "primary",
                                        font=self.f_small)
        self.btn_new_backup.pack(side="right", padx=p(6))

        self.table_bak = widgets.DataTable(
            self,
            columns=[
                widgets.Column("name", "文件名", p(230), sortable=True),
                widgets.Column("created", "备份时间", p(180), sortable=True),
                widgets.Column("size", "文件大小", p(100), anchor="e", sortable=True),
                widgets.Column("files", "文件数", p(80), anchor="e", sortable=True),
                widgets.Column("note", "备注", p(200), sortable=True, stretch=True),
                widgets.Column("verify", "校验", p(90), anchor="center"),
                widgets.Column("__actions__", "操作", p(240), anchor="center"),
            ],
            bg=C["panel"], header_bg=C["panel2"], border=C["border"], text_color=C["text"],
            muted=C["muted"], sel_bg=C["sel"], row_height=self.row_height, visible_rows=7,
            checkable=True, font=self.f_body, small_font=self.f_small,
            on_change=self._on_selection_change, on_sort=self._apply_sort,
        )
        self.table_bak.pack(side="top", fill="both", expand=True, padx=p(16), pady=(0, p(6)))

        batch = tk.Frame(self, bg=C["bg"])
        batch.pack(side="bottom", fill="x", padx=p(16), pady=(0, p(4)))
        self.lbl_sel = tk.Label(batch, text="已选 0 项", bg=C["bg"], fg=C["muted"],
                                font=self.f_small)
        self.lbl_sel.pack(side="left")
        self.btn_batch_primary = self._btn(batch, "批量删除", self.batch_delete, "danger",
                                           font=self.f_small)
        self.btn_batch_primary.pack(side="right")
        self.btn_batch_restore = self._btn(batch, "批量还原", self.batch_restore,
                                           "ok", font=self.f_small)
        self.btn_batch_lock = self._btn(batch, "批量锁定", self.batch_lock, "ghost",
                                        font=self.f_small)
        self.btn_batch_lock.pack(side="right", padx=p(6))
        self.btn_batch_unlock = self._btn(batch, "批量解锁", self.batch_unlock, "ghost",
                                          font=self.f_small)
        self.btn_batch_unlock.pack(side="right", padx=p(6))

        # 让表格吃掉余下的高度
        self.after_idle(self._refresh_sort_marks)

    # -- 状态 --------------------------------------------------------------

    def status(self, text: str, color: str = ""):
        self.lbl_status.configure(text=text, fg=color or C["muted"])

    def _on_selection_change(self):
        count = len(self.table_bak.selected_keys())
        self.lbl_sel.configure(text=f"已选 {count} 项")
        enabled = count > 0
        for button in (self.btn_batch_primary, self.btn_batch_lock,
                       self.btn_batch_unlock, self.btn_batch_restore):
            button.configure(state="normal" if enabled else "disabled")

    def _refresh_sort_marks(self):
        self.table_bak.sort_key = self.sort_key
        self.table_bak.sort_reverse = self.sort_reverse
        self.table_bak._update_sort_marks()

    def _apply_sort(self, key: str, reverse: bool):
        self.sort_key = key
        self.sort_reverse = reverse
        self._fill_backups()

    # -- 载入 --------------------------------------------------------------

    def open_cloud(self):
        """打开云端备份管理（只看/下载/删除云端；上传只传当前勾选的备份）。"""
        from .ui_cloud import CloudBackupDialog
        selected = [b for b in self._selected() if not b.deleted]
        CloudBackupDialog(self.app, self.game, self.manager, selected)

    def open_cloud_settings(self):
        """打开云服务密钥设置（DPAPI 加密后写用户环境变量）。"""
        from .ui_cloud import CloudSettingsDialog
        CloudSettingsDialog(self.app)

    def _run(self, work, done, on_error=None):
        """跑一个存档后台任务。

        存档操作和游戏列表扫描互不相干，所以用 ``app.run_detached``，
        绝不共用 ``app._busy``：否则扫描期间打开本窗口会静默什么都不做。
        窗口内部用自己的 ``_task`` 标记做串行保护。
        """
        if self._task:
            messagebox.showinfo("请稍候", "上一个存档操作还没结束，请稍等。", parent=self)
            return
        self._task = True

        def finish(callback, value):
            self._task = False
            if callback:
                callback(value)

        self.app.run_detached(work,
                              lambda result: finish(done, result),
                              lambda exc: finish(on_error, exc))

    def reload(self):
        removed = self.manager.purge_expired()
        self.status("正在扫描…")
        self.progress.configure(value=15)

        def work():
            locations = [
                loc for loc in savemod.discover_saves(
                    appid=self.game.appid,
                    game_name=self.game.name,
                    installdir=self.game.installdir,
                    install_path=self.game.install_path,
                    steam_root=self.app.steam_root or "",
                    account_id=self.app.account.account_id,
                    custom_paths=self.app.store.custom_save_paths(self.game.appid),
                )
                if not self.manager.is_guarded(loc.path)
            ]
            backups = self.manager.list_backups(self.game.appid, include_deleted=True)
            for backup in backups:
                if not backup.verify_status:
                    backup.verify_status = ""
            return locations, backups, removed

        def done(result):
            self.locations, self.backups, purged = result
            self.progress.configure(value=0)
            self._fill_locations()
            self._fill_backups()
            note = f"，回收站已自动清理 {purged} 份过期备份" if purged else ""
            total = sum(l.size for l in self.locations)
            self.status(f"发现 {len(self.locations)} 处存档（{savemod.human_size(total)}），"
                        f"备份 {len([b for b in self.backups if not b.deleted])} 份{note}")

        self._run(work, done)

    def _fill_locations(self):
        rows = []
        for index, loc in enumerate(self.locations):
            rows.append({
                "key": index,
                "cells": {
                    "kind": KIND_LABEL.get(loc.kind, loc.kind),
                    "path": loc.path,
                    "size": loc.size_text,
                    "files": loc.file_count,
                    "mtime": loc.modified_text,
                },
                "fg": C["dim"] if loc.missing else C["text"],
            })
        self.table_loc.set_rows(rows, empty_text="没有检测到存档位置（可用「添加存档路径…」手动指定）")
        self.lbl_loc_count.configure(text=f"{len(self.locations)} 处")

    def _sorted_backups(self) -> List[savemod.BackupInfo]:
        items = [b for b in self.backups if b.deleted == self.show_trash]
        key = SORT_FIELDS.get(self.sort_key, SORT_FIELDS["created"])
        try:
            items.sort(key=key, reverse=self.sort_reverse)
        except TypeError:
            items.sort(key=lambda b: b.created, reverse=self.sort_reverse)
        return items

    def _fill_backups(self):
        items = self._sorted_backups()
        self.visible = items
        last_used = self.app.store.last_restore(self.game_appid)
        rows = []
        for index, backup in enumerate(items):
            used = bool(last_used) and backup.name == last_used and not backup.deleted
            cells = {
                "name": ("[已锁定] " if backup.locked else "") + backup.name,
                "created": backup.created_text,
                "size": backup.size_text,
                "files": backup.file_count,
                "note": backup.note or "—",
                "verify": backup.verify_text,
            }
            if used:
                cells["name"] = "★ " + cells["name"]
                cells["note"] = (cells["note"] + "   （上次恢复使用）") if cells["note"] != "—" \
                    else "（上次恢复使用）"
            rows.append({
                "key": index,
                "checked": False,
                "cells": cells,
                "fg": self._verify_color(backup),
                # 上次用来恢复的那份高亮，一眼能看出是哪个文件做的替换
                "bg": C["accent_dark"] if used else (C["panel2"] if backup.locked else C["panel"]),
                "hover_bg": C["sel"],
                "actions": self._row_actions(backup, index),
                "on_double": (lambda b=backup: self.edit_note_for(b)) if not backup.locked else None,
            })
        empty = ("回收站是空的" if self.show_trash
                 else "还没有备份，点右上角「新建备份」创建第一份")
        self.table_bak.set_rows(rows, empty_text=empty)
        self._refresh_sort_marks()

        live = len([b for b in self.backups if not b.deleted])
        trashed = len([b for b in self.backups if b.deleted])
        self.lbl_backup_root.configure(text=self.manager.backup_root)
        self.lbl_bak_title.configure(text="回收站" if self.show_trash else "备份历史")
        self.lbl_bak_count.configure(text=f"（{trashed if self.show_trash else live} 份）")
        self.btn_trash.configure(text=("← 返回备份列表" if self.show_trash
                                       else f"显示回收站（{trashed}）"))
        self.btn_new_backup.configure(state="disabled" if self.show_trash else "normal")
        self.btn_batch_primary.configure(
            text="彻底删除" if self.show_trash else "批量删除")
        if self.show_trash:
            self.btn_batch_lock.pack_forget()
            self.btn_batch_unlock.pack_forget()
            self.btn_batch_restore.pack(side="right", padx=self.app.px(6))
        else:
            self.btn_batch_restore.pack_forget()
            self.btn_batch_unlock.pack(side="right", padx=self.app.px(6))
            self.btn_batch_lock.pack(side="right", padx=self.app.px(6))
        self._on_selection_change()

    def _verify_color(self, backup: savemod.BackupInfo) -> str:
        if backup.verify_status == "ok":
            return C["ok"]
        if backup.verify_status in ("corrupt", "missing"):
            return C["bad"]
        return C["text"]

    def _row_actions(self, backup: savemod.BackupInfo, index: int) -> List[widgets.RowButton]:
        if backup.deleted:
            return [
                widgets.RowButton("还原", lambda b=backup: self.restore_deleted([b]), "ok"),
                widgets.RowButton("校验", lambda b=backup: self._verify([b])),
                widgets.RowButton("彻底删除", lambda b=backup: self.purge_forever([b]), "danger"),
            ]
        return [
            widgets.RowButton("恢复", lambda b=backup: self.restore_backup(b), "primary"),
            widgets.RowButton("校验", lambda b=backup: self._verify([b])),
            widgets.RowButton("解锁" if backup.locked else "锁定",
                              lambda b=backup: self.toggle_lock([b])),
            widgets.RowButton("删除", lambda b=backup: self.soft_delete([b]), "danger"),
        ]

    # -- 选择 --------------------------------------------------------------

    def _selected(self, require: bool = True) -> List[savemod.BackupInfo]:
        out = []
        for index in self.table_bak.selected_indices():
            try:
                out.append(self.visible[index])
            except (IndexError, AttributeError):
                continue
        if not out and require:
            messagebox.showinfo("请先选择", "请先勾选要操作的行（点表头的复选框可全选）。",
                                parent=self)
        return out

    def toggle_trash(self):
        self.show_trash = not self.show_trash
        self._fill_backups()

    # -- 备份 --------------------------------------------------------------

    def create_backup(self):
        if not self.locations:
            messagebox.showinfo("没有可备份的存档",
                                "没有检测到任何存档位置。\n可以用「添加存档路径…」手动指定。",
                                parent=self)
            return
        total = sum(l.size for l in self.locations)
        if not messagebox.askyesno(
            "新建备份",
            f"将打包以下 {len(self.locations)} 处存档位置（合计 {savemod.human_size(total)}）：\n\n"
            + "\n".join(f"  · {l.path}" for l in self.locations[:6])
            + "\n\n备份过程只读取原始存档，不会修改它们。\n\n确定继续吗？",
            parent=self,
        ):
            return

        note = simpledialog.askstring("备注", "给这次备份写个备注（可留空）：",
                                      parent=self, initialvalue="") or ""

        def work():
            def progress(index, count, label):
                self.app.set_status(f"正在备份 {index}/{count}：{label}")
            return self.manager.create_backup(self.game.appid, self.game.display_name,
                                              self.locations, note=note, progress=progress)

        def done(info):
            self.progress.configure(value=0)
            self.reload()
            self.status(f"备份完成：{info.name}（{info.file_count} 个文件，{info.size_text}）",
                        C["ok"])

        self.status("正在备份…")
        self.progress.configure(value=30)
        self._run(work, done)

    # -- 恢复 --------------------------------------------------------------

    def restore_backup(self, backup: savemod.BackupInfo):
        paths = "\n".join(f"  · {s.get('path', '')}" for s in backup.sources[:6])
        if not messagebox.askyesno(
            "确认恢复（存档替换）",
            f"将用备份「{backup.name}」替换以下位置的现有存档：\n\n{paths}\n\n"
            f"备份时间：{backup.created_text}\n"
            + (f"备注：{backup.note}\n" if backup.note else "")
            + "\n替换前会自动对当前存档再做一份备份，以便回退。\n\n确定继续吗？",
            parent=self, icon="warning",
        ):
            return

        def work():
            live = [
                savemod.SaveLocation(appid=self.game.appid, path=str(s.get("path", ""))).refresh()
                for s in backup.sources if s.get("path")
            ]
            live = [l for l in live if l.file_count and not self.manager.is_guarded(l.path)]
            safety = None
            if live:
                try:
                    safety = self.manager.create_backup(self.game.appid, self.game.display_name, live,
                                                        note="替换前自动备份")
                except savemod.SaveError:
                    safety = None
            report = self.manager.restore_backup(backup)
            return report, safety

        def done(result):
            report, safety = result
            self.progress.configure(value=0)
            # 记住这次用来恢复的是哪一份，列表里会高亮出来
            self.app.store.set_last_restore(self.game_appid, backup.name)
            self.reload()
            extra = f"\n已自动保留替换前的存档：{safety.name}" if safety else ""
            self.status(f"恢复完成：{report['files']} 个文件（来源 {backup.name}）", C["ok"])
            messagebox.showinfo(
                "恢复完成",
                f"已用「{backup.name}」还原 {report['files']} 个文件"
                f"（{savemod.human_size(report['bytes'])}）。{extra}",
                parent=self,
            )

        self.status("正在恢复…")
        self.progress.configure(value=40)
        self._run(work, done)

    # -- 锁定 / 备注 / 校验 ------------------------------------------------

    def toggle_lock(self, backups: List[savemod.BackupInfo]):
        messages = []
        for backup in backups:
            try:
                messages.append(f"{backup.name}：{self.manager.set_locked(backup, not backup.locked)}")
            except savemod.SaveError as exc:
                messages.append(f"{backup.name}：{exc}")
        self._fill_backups()
        self.status("；".join(messages[:2]) or "已更新锁定状态", C["warn"])

    def batch_lock(self):
        self.toggle_lock([b for b in self._selected() if not b.locked])

    def batch_unlock(self):
        self.toggle_lock([b for b in self._selected() if b.locked])

    def edit_note(self):
        targets = self._selected()
        if not targets:
            return
        self.edit_note_for(targets[0])

    def edit_note_for(self, backup: savemod.BackupInfo):
        if backup.locked:
            messagebox.showinfo("已锁定", "该备份已锁定，请先解锁再修改备注。", parent=self)
            return
        value = simpledialog.askstring("编辑备注", f"为「{backup.name}」填写备注：",
                                       parent=self, initialvalue=backup.note or "")
        if value is None:
            return
        try:
            self.manager.set_note(backup, value.strip())
        except savemod.SaveError as exc:
            messagebox.showerror("修改失败", str(exc), parent=self)
            return
        self._fill_backups()
        self.status(f"备注已更新：{backup.name}", C["ok"])

    def verify_selected(self):
        targets = self._selected()
        if not targets:
            return
        self._verify(targets)

    def _verify(self, targets: List[savemod.BackupInfo]):
        def work():
            results = []
            for backup in targets:
                status, detail = self.manager.verify_backup(backup)
                results.append((backup.name, status, detail))
            return results

        def done(results):
            self.progress.configure(value=0)
            self._fill_backups()
            bad = [r for r in results if r[1] != "ok"]
            if bad:
                messagebox.showwarning(
                    "校验发现异常",
                    "\n".join(f"  · {name}：{detail}" for name, _s, detail in bad[:8]),
                    parent=self)
            self.status(f"校验完成：{len(results)} 份，{len(bad)} 份异常",
                        C["bad"] if bad else C["ok"])

        self.status("正在校验…")
        self.progress.configure(value=60)
        self._run(work, done)

    # -- 删除 / 还原 -------------------------------------------------------

    def soft_delete(self, backups: List[savemod.BackupInfo]):
        locked = [b for b in backups if b.locked]
        if locked:
            messagebox.showinfo(
                "已锁定，无法删除",
                "以下备份处于锁定状态，请先解锁：\n"
                + "\n".join(f"  · {b.name}" for b in locked[:6]),
                parent=self)
            backups = [b for b in backups if not b.locked]
        if not backups:
            return
        if not messagebox.askyesno(
            "移入回收站",
            f"将把 {len(backups)} 份备份移入回收站：\n\n"
            + "\n".join(f"  · {b.name}" for b in backups[:6])
            + f"\n\n它们会从列表隐藏，但保留 {savemod.TRASH_KEEP_DAYS} 天，"
              f"期间可以随时还原；超过 {savemod.TRASH_KEEP_DAYS} 天才会被彻底清除。\n\n确定继续吗？",
            parent=self, icon="warning",
        ):
            return
        moved, refused = self.manager.soft_delete(backups)
        self.reload()
        if refused:
            messagebox.showwarning("部分未处理", "\n".join(refused[:6]), parent=self)
        self.status(f"已移入回收站 {moved} 份（保留 {savemod.TRASH_KEEP_DAYS} 天）", C["warn"])

    def batch_delete(self):
        targets = self._selected()
        if not targets:
            return
        if self.show_trash:
            self.purge_forever(targets)
        else:
            self.soft_delete(targets)

    def restore_deleted(self, backups: List[savemod.BackupInfo]):
        moved, refused = self.manager.restore_deleted(backups)
        self.reload()
        if refused:
            messagebox.showwarning("部分未还原", "\n".join(refused[:6]), parent=self)
        self.status(f"已还原 {moved} 份备份", C["ok"])

    def batch_restore(self):
        targets = [b for b in self._selected() if b.deleted]
        if not targets:
            return
        self.restore_deleted(targets)

    def purge_forever(self, backups: List[savemod.BackupInfo]):
        if not messagebox.askyesno(
            "彻底删除",
            f"将永久删除 {len(backups)} 份备份，**无法恢复**：\n\n"
            + "\n".join(f"  · {b.name}" for b in backups[:6])
            + "\n\n确定继续吗？",
            parent=self, icon="warning", default="no",
        ):
            return
        removed, refused = self.manager.purge_forever(backups)
        self.reload()
        if refused:
            messagebox.showwarning("部分未删除", "\n".join(refused[:6]), parent=self)
        self.status(f"已彻底删除 {removed} 份备份", C["warn"])

    # -- 备份目录 / 路径 ---------------------------------------------------

    def change_backup_root(self):
        chosen = filedialog.askdirectory(title="选择备份目录", parent=self,
                                         initialdir=self.manager.backup_root)
        if not chosen:
            return
        chosen = os.path.abspath(chosen)
        if os.path.normcase(chosen) == os.path.normcase(self.manager.backup_root):
            return
        move = False
        if os.path.isdir(self.manager.backup_root) and os.listdir(self.manager.backup_root):
            answer = messagebox.askyesnocancel(
                "是否迁移已有备份",
                f"当前备份目录里已有内容：\n{self.manager.backup_root}\n\n"
                f"要把它们迁移到新目录吗？\n{chosen}\n\n"
                "选「是」迁移（目标已存在的条目会跳过）；\n"
                "选「否」只切换目录，旧备份留在原处；\n"
                "选「取消」放弃本次更改。",
                parent=self,
            )
            if answer is None:
                return
            move = bool(answer)
        try:
            message = self.manager.change_backup_root(chosen, move=move)
        except OSError as exc:
            messagebox.showerror("切换失败", str(exc), parent=self)
            return
        self.app.store.set("backup_root", self.manager.backup_root)
        self.app.store.save_config()
        self.reload()
        self.status(message, C["ok"])

    def add_custom(self):
        chosen = filedialog.askdirectory(title="选择该游戏的存档目录", parent=self)
        if not chosen:
            return
        if self.manager.is_guarded(chosen):
            messagebox.showwarning(
                "不能添加",
                "该路径位于工具目录或备份目录内，出于安全考虑不允许作为存档位置。",
                parent=self)
            return
        self.app.store.add_save_path(self.game.appid, chosen)
        self.reload()

    def open_location(self):
        if not self.locations:
            messagebox.showinfo("提示", "还没有检测到存档位置。", parent=self)
            return
        self._open(self.locations[0].path)

    def open_backup_dir(self):
        os.makedirs(self.manager.backup_root, exist_ok=True)
        self._open(self.manager.backup_root)

    def _open(self, path: str):
        target = path if os.path.isdir(path) else os.path.dirname(path)
        if not os.path.isdir(target):
            messagebox.showwarning("提示", "目录不存在。", parent=self)
            return
        try:
            os.startfile(target)  # noqa: S606
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc), parent=self)
