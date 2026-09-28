"""云备份界面：①密钥设置（加密存环境变量） ②云端备份管理（查看/下载/上传/删除）。

设计要点
--------
* **界面上永远不显示完整密钥**：已保存的密钥只显示尾号（``****abcd``），
  输入框留空 = 保持原值，想改才填；
* 保存时用 :mod:`sat.secure` 走 DPAPI 加密 → 写用户环境变量，**不落程序配置文件**；
  写不进去（权限受限）就弹出 ``setx`` 命令让用户自己执行；
* 所有网络操作都放到后台线程（``app.run_detached``），界面不卡。
"""

from __future__ import annotations

import os
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Dict, List, Optional

from . import cloud, secure
from .ui import C, EL
from . import widgets


def copy_widget_text(app, widget) -> str:
    """把某个 Label/Text 里的文字复制到剪贴板（报错信息要能直接贴给开发者）。

    内容里绝对不会包含密钥：写进这些控件的文案都过了脱敏。
    """
    try:
        if isinstance(widget, tk.Text):
            text = widget.get("1.0", "end").strip()
        else:
            text = str(widget.cget("text") or "")
    except tk.TclError:
        return ""
    if not text:
        app.set_status("当前没有可复制的信息")
        return ""
    try:
        app.clipboard_clear()
        app.clipboard_append(text)
        app.update_idletasks()
    except tk.TclError:
        pass
    app.set_status(f"已复制到剪贴板（{len(text)} 字），可直接粘贴")
    return text


class CloudSettingsDialog(tk.Toplevel):
    """云服务密钥设置：左边选服务，右边填该服务的必填参数。"""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        p = app.px
        self.provider = "aliyun"
        self.entries: Dict[str, tk.Entry] = {}

        self.title("云备份设置")
        self.configure(bg=C["panel"])
        self.transient(app)
        self.grab_set()
        app.center_on_parent(self, p(760), p(600))
        self.minsize(p(700), p(520))         # 别固定死高度：字段多时下面会被顶出去

        tk.Label(self, text="云备份设置", bg=C["panel"], fg=C["text"],
                 font=app.f_title).pack(anchor="w", padx=p(20), pady=(p(18), p(4)))
        tk.Label(self,
                 text="密钥会用 Windows DPAPI 加密后写入你的用户环境变量"
                      "（SAT_CLOUD_*），不保存在程序配置文件里；\n"
                      "只有本机本账户能解开。界面上只显示尾号，日志和报错都不含密钥。",
                 bg=C["panel"], fg=C["muted"], justify="left",
                 font=app.f_small).pack(anchor="w", padx=p(20))

        body = tk.Frame(self, bg=C["panel"])
        body.pack(fill="both", expand=True, padx=p(20), pady=p(14))

        # ---- 左：服务列表 ----
        left = tk.Frame(body, bg=C["panel"])
        left.pack(side="left", fill="y")
        self.provider_buttons: Dict[str, widgets.RoundedButton] = {}
        for key, meta in cloud.PROVIDERS.items():
            button = app._button(left, str(meta["label"]), lambda k=key: self.select(k),
                                 "ghost", font=app.f_body, width=14)
            button.pack(fill="x", pady=p(3))
            self.provider_buttons[key] = button

        # ---- 右：参数表单 ----
        self.form = tk.Frame(body, bg=C["panel2"])
        self.form.pack(side="left", fill="both", expand=True, padx=(p(16), 0))

        self.lbl_state = tk.Label(self, text="", bg=C["panel2"], fg=C["muted"],
                                  font=app.f_small, justify="left", anchor="w",
                                  padx=app.px(10), pady=app.px(8), wraplength=p(700))
        self.lbl_state.pack(fill="x", padx=p(20), pady=(0, p(6)))

        footer = tk.Frame(self, bg=C["panel"])
        footer.pack(fill="x", padx=p(20), pady=(p(8), p(18)))
        app._button(footer, "保存", self.save, "primary").pack(side="right")
        self.btn_test = app._button(footer, "测试连接", self.test_connection, "ghost")
        self.btn_test.pack(side="right", padx=p(8))
        app._button(footer, "复制信息", lambda: copy_widget_text(app, self.lbl_state),
                    "ghost").pack(side="right")
        app._button(footer, "清除该云服务密钥", self.clear, "danger").pack(
            side="right", padx=p(8))
        app._button(footer, "关闭", self.destroy, "ghost").pack(side="right", padx=p(8))

        self.select(self.provider)

    # -- 表单 --------------------------------------------------------------

    def select(self, provider: str):
        self.provider = provider
        for key, button in self.provider_buttons.items():
            button.configure(kind=None) if False else None
            button.configure(bg=C["panel3"] if key == provider else C["panel"],
                             fg=C["text"] if key == provider else C["muted"])
        for child in self.form.winfo_children():
            child.destroy()
        self.entries.clear()

        p = self.app.px
        stored = secure.load_secret(provider)
        tk.Label(self.form, text=str(cloud.PROVIDERS[provider]["label"]),
                 bg=C["panel2"], fg=C["text"], font=self.app.f_h2).pack(
            anchor="w", padx=p(14), pady=(p(12), p(6)))
        for field in cloud.PROVIDERS[provider]["fields"]:
            key = str(field["key"])
            row = tk.Frame(self.form, bg=C["panel2"])
            row.pack(fill="x", padx=p(14), pady=p(3))
            label = str(field["label"]) + ("　*" if field.get("required") else "")
            tk.Label(row, text=label, bg=C["panel2"], fg=C["muted"], width=26, anchor="w",
                     font=self.app.f_small).pack(side="left")
            entry = tk.Entry(row, bg=C["panel"], fg=C["text"], relief="flat",
                             insertbackground=C["text"], highlightthickness=1,
                             highlightbackground=C["border"], highlightcolor=EL["primary"],
                             font=self.app.f_small)
            entry.pack(side="left", fill="x", expand=True, ipady=p(4))
            self.entries[key] = entry
        tk.Label(self.form, text="留空的项 = 保持已保存的值不变", bg=C["panel2"],
                 fg=C["dim"], font=self.app.f_tiny).pack(anchor="w", padx=p(14),
                                                         pady=(p(6), p(12)))
        self.show_state(stored)
        if str(stored.get("prefix") or "") == "":
            for field in cloud.PROVIDERS[provider]["fields"]:
                if field.get("default"):
                    self.entries[str(field["key"])].insert(0, str(field["default"]))

    def show_state(self, stored: Dict[str, object]):
        source = secure.secret_source(self.provider)
        if source == "none":
            text, color = "该云服务尚未配置密钥。", C["muted"]
        else:
            bits = []
            for field in cloud.PROVIDERS[self.provider]["fields"]:
                key = str(field["key"])
                value = str(stored.get(key) or "")
                if not value or key == "prefix":
                    continue
                bits.append(f"{field['label']}={secure.mask(value) if field.get('secret') else value}")
            how = "DPAPI 加密" if source == "dpapi" else "明文 JSON（你自己设置的）"
            text = f"当前密钥来自环境变量 {secure.env_name(self.provider)}（{how}）：  " + \
                   "　".join(bits)
            color = C["ok"]
        missing = cloud.describe_missing(self.provider)
        if missing:
            text += f"\n还缺：{'、'.join(missing)}"
        self.lbl_state.configure(text=text, fg=color)

    # -- 动作 --------------------------------------------------------------

    def save(self):
        stored = secure.load_secret(self.provider)
        payload: Dict[str, object] = dict(stored)
        for key, entry in self.entries.items():
            value = entry.get().strip()
            if value:
                payload[key] = value
        missing = [str(f["label"]) for f in cloud.PROVIDERS[self.provider]["fields"]
                   if f.get("required") and not str(payload.get(str(f["key"])) or "").strip()]
        if missing:
            self.lbl_state.configure(text=f"还有必填项没填：{'、'.join(missing)}", fg=C["bad"])
            return
        try:
            name = secure.save_secret(self.provider, payload)
        except secure.SecretError as exc:
            self.app.clipboard_clear()
            self.app.clipboard_append(str(exc).split("setx", 1)[-1].join(["setx", ""]))
            self.lbl_state.configure(
                text=str(exc) + "\n（命令已复制到剪贴板，管理员/普通命令行里执行一次即可）",
                fg=C["warn"])
            return
        for entry in self.entries.values():
            entry.delete(0, "end")
        self.show_state(secure.load_secret(self.provider))
        self.app.set_status(f"已加密保存到环境变量 {name}（本机本账户可解）")

    def clear(self):
        secure.clear_secret(self.provider)
        self.select(self.provider)
        self.app.set_status(f"已清除 {cloud.PROVIDERS[self.provider]['label']} 的密钥")

    def test_connection(self):
        """点一下就知道卡在哪：DNS / 内网地址 / 签名 / Bucket 地域。

        结果会**同时**做三件事，保证不会「点了没反应」：
        ① 弹窗（成功/失败一目了然，弹窗里的字还能选中复制）
        ② 写进对话框里的提示块（可点「复制信息」）
        ③ 写进主界面状态栏
        """
        from tkinter import messagebox

        provider = self.provider
        missing = cloud.describe_missing(provider)
        if missing:
            text = f"还没填完，缺：{'、'.join(missing)}"
            self.lbl_state.configure(text="❌ " + text, fg=C["bad"])
            messagebox.showwarning("测试连接", text, parent=self)
            return
        self._tick = 0
        self._testing = True
        self.lbl_state.configure(text="⏳ 正在测试连接…（最长等 8 秒）", fg=C["muted"])
        self.btn_test.configure(state="disabled", text="测试中…")
        self.app.set_status("正在测试云存储连接…")

        def tick():                       # 秒级进度：让用户看到确实在跑
            if not self._testing:
                return
            self._tick += 1
            try:
                self.lbl_state.configure(
                    text=f"⏳ 正在测试连接… 已等待 {self._tick} 秒"
                         "（最长 8 秒；超时 = 网络不通或 Endpoint 不对）")
            except tk.TclError:
                return
            self.after(1000, tick)

        self.after(1000, tick)

        def work():
            try:
                return cloud.get_client(provider).test(timeout=8.0)
            except Exception as exc:  # noqa: BLE001
                return f"❌ {exc}"

        def done(message: str):
            self._testing = False
            ok = message.startswith("✅")
            self.btn_test.configure(state="normal", text="测试连接")
            self.lbl_state.configure(text=message, fg=C["ok"] if ok else C["bad"])
            self.app.set_status(message.splitlines()[0])
            try:
                if ok:
                    messagebox.showinfo("测试连接成功", message, parent=self)
                else:
                    messagebox.showerror("测试连接失败", message, parent=self)
            except tk.TclError:
                pass

        self.app.run_detached(work, done, quiet=True)


class CloudBackupDialog(tk.Toplevel):
    """云端备份管理：查看 / 下载 / 删除远端备份，也能把本地备份传上去。"""

    def __init__(self, app, game, manager, selected=None):
        super().__init__(app)
        self.app = app
        self.game = game
        self.manager = manager
        self.selected = list(selected or [])      # 只上传列表里勾选的那些
        self.keys: List[str] = []
        p = app.px

        self.title(f"云备份 — {game.display_name}")
        self.configure(bg=C["panel"])
        self.transient(app)
        app.center_on_parent(self, p(900), p(600))

        head = tk.Frame(self, bg=C["panel"])
        head.pack(fill="x", padx=p(20), pady=(p(16), p(6)))
        tk.Label(head, text=f"云备份 — {game.display_name}", bg=C["panel"], fg=C["text"],
                 font=app.f_title).pack(side="left")
        self.lbl_provider = tk.Label(head, text="", bg=C["panel"], fg=C["muted"],
                                     font=app.f_small)
        self.lbl_provider.pack(side="right")

        self.lbl_tip = tk.Label(self, text="", bg=C["panel"], fg=C["muted"],
                                font=app.f_small, justify="left", anchor="w",
                                wraplength=p(840))
        self.lbl_tip.pack(fill="x", padx=p(20))

        bar = tk.Frame(self, bg=C["panel"])
        bar.pack(fill="x", padx=p(20), pady=(p(10), p(4)))
        app._button(bar, "刷新云端列表", self.refresh, "ghost",
                    font=app.f_small).pack(side="left")
        app._button(bar, f"上传选中备份（{len(selected or [])}）", self.upload, "primary",
                    font=app.f_small).pack(side="left", padx=p(8))
        app._button(bar, "设置密钥…", lambda: CloudSettingsDialog(app), "ghost",
                    font=app.f_small).pack(side="left")

        holder = tk.Frame(self, bg=C["panel2"])
        holder.pack(fill="both", expand=True, padx=p(20), pady=p(10))
        self.list_canvas = tk.Canvas(holder, bg=C["panel2"], highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(holder, orient="vertical", command=self.list_canvas.yview)
        self.list_canvas.configure(yscrollcommand=vsb.set)
        self.list_canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.list_host = tk.Frame(self.list_canvas, bg=C["panel2"])
        self._window = self.list_canvas.create_window((0, 0), window=self.list_host, anchor="nw")
        self.list_host.bind("<Configure>", lambda _e: self.list_canvas.configure(
            scrollregion=self.list_canvas.bbox("all")))
        self.list_canvas.bind("<Configure>", lambda e: self.list_canvas.itemconfigure(
            self._window, width=e.width))

        self.lbl_status = tk.Label(self, text="", bg=C["panel"], fg=C["muted"],
                                   font=app.f_small, anchor="w", justify="left",
                                   wraplength=p(840))
        self.lbl_status.pack(fill="x", padx=p(20), pady=(0, p(6)))
        app._button(self, "复制信息", lambda: copy_widget_text(app, self.lbl_status),
                    "ghost", font=app.f_small).pack(side="right", padx=p(20), pady=(0, p(16)))
        app._button(self, "关闭", self.destroy, "ghost").pack(
            side="right", padx=p(8), pady=(0, p(16)))

        self.refresh()

    # -- 展示 --------------------------------------------------------------

    def provider(self) -> str:
        return str(self.app.store.get("cloud_provider") or "aliyun")

    def status(self, text: str, color: str = ""):
        self.lbl_status.configure(text=text, fg=color or C["muted"])

    def _fill_list(self, message: str = ""):
        for child in self.list_host.winfo_children():
            child.destroy()
        p = self.app.px
        if not self.keys:
            tk.Label(self.list_host, text=message or "云端暂无该游戏的备份",
                     bg=C["panel2"], fg=C["muted"], font=self.app.f_body).pack(pady=p(24))
            return
        for key in self.keys:
            row = tk.Frame(self.list_host, bg=C["panel2"])
            row.pack(fill="x", padx=p(10), pady=p(3))
            tk.Label(row, text=key.split("/")[-1], bg=C["panel2"], fg=C["text"],
                     font=self.app.f_small, anchor="w").pack(side="left")
            self.app._button(row, "下载", lambda k=key: self.download(k), "primary",
                             font=self.app.f_tiny).pack(side="right")
            self.app._button(row, "删除", lambda k=key: self.delete(k), "danger",
                             font=self.app.f_tiny).pack(side="right", padx=p(6))
            tk.Label(row, text=key, bg=C["panel2"], fg=C["dim"],
                     font=self.app.f_tiny, anchor="e").pack(side="right", padx=p(8))

    def refresh(self):
        provider = self.provider()
        self.lbl_provider.configure(text=f"当前云服务：{cloud.PROVIDERS[provider]['label']}")
        missing = cloud.describe_missing(provider)
        if missing:
            self.lbl_tip.configure(
                text=f"还没配置 {cloud.PROVIDERS[provider]['label']} 的密钥（缺："
                     f"{'、'.join(missing)}）。点「设置密钥…」填一次即可。", fg=C["warn"])
            self._fill_list("未配置云服务")
            return
        self.lbl_tip.configure(
            text=f"远端目录：{cloud.DEFAULT_PREFIX}/<游戏名>/ —— 只上传你在存档列表里勾选的备份；本游戏会传到 "
                 f"{cloud.cloud_key(self.game.display_name, '<备份名>', str(secure.load_secret(provider).get('prefix') or cloud.DEFAULT_PREFIX))}",
            fg=C["muted"])
        self.status("正在读取云端列表…")
        game = self.game

        def work():
            return cloud.list_backups(provider, game.display_name)

        def done(keys):
            self.keys = sorted(keys)
            self._fill_list()
            self.status(f"云端共 {len(self.keys)} 份备份")

        def failed(exc):
            self.keys = []
            self._fill_list(f"读取失败：{exc}")
            self.status(f"读取失败：{exc}", C["bad"])

        self.app.run_detached(work, done, failed, quiet=True)

    # -- 动作 --------------------------------------------------------------

    def upload(self):
        """只上传**在存档列表里勾选**的备份（不是无脑全传）。"""
        from tkinter import messagebox

        backups = [b for b in self.selected if not getattr(b, "deleted", False)]
        if not backups:
            self.status("没有勾选任何备份：请先在存档列表里勾选要上传的备份", C["warn"])
            messagebox.showinfo(
                "先勾选备份",
                "云备份只上传你在存档列表里**勾选**的那些备份。\n\n"
                "回到存档管理的「备份历史」表格，勾选需要的行（表头复选框可全选），\n"
                "再打开这里点「上传选中备份」。", parent=self)
            return
        provider = self.provider()
        game = self.game
        self.status(f"正在上传选中的 {len(backups)} 份备份…")

        def work():
            done = 0
            errors = []
            for backup in backups:
                try:
                    cloud.upload_backup(provider, game.display_name, backup.name, backup.folder)
                    self.manager.mark_cloud(game.appid, backup.name, provider)
                    done += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{backup.name}: {exc}")
            return done, errors

        def finished(result):
            done, errors = result
            self.status(f"上传完成 {done} 份" + (f"，失败 {len(errors)} 份：{errors[0]}"
                                              if errors else ""),
                        C["ok"] if not errors else C["warn"])
            self.refresh()

        self.app.run_detached(work, finished, quiet=True)

    def download(self, key: str):
        name = key.split("/")[-1].rsplit(".zip", 1)[0]
        target = os.path.join(self.manager.backup_root, str(self.game.appid), f"{name}_云端")
        provider = self.provider()
        self.status(f"正在下载 {name}…")

        def work():
            return cloud.download_backup(provider, key, target)

        def done(count):
            self.manager.mark_cloud(self.game.appid, f"{name}_云端", provider)
            self.status(f"已下载并解包 {count} 个文件到 {target}", C["ok"])

        self.app.run_detached(work, done, quiet=True)

    def delete(self, key: str):
        from tkinter import messagebox
        if not messagebox.askyesno("删除云端备份", f"确定删除云端的\n{key}\n吗？", parent=self):
            return
        provider = self.provider()

        def work():
            cloud.delete_backup(provider, key)
            return True

        def done(_ok):
            self.status("已删除远端文件", C["ok"])
            self.refresh()

        self.app.run_detached(work, done, quiet=True)
