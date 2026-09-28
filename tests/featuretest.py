"""针对本轮改动功能的定向测试（不跑全量回归）。

覆盖：
1. 本地化名：中英混排不再被截断（``鬼武者 Way of the Sword``）
2. 按钮：边框连续（双层实心）＋ Element UI 悬停/按下/禁用配色
3. 游玩时长：从 localconfig.vdf 读到 Playtime / LastPlayed
4. 扫描顺序：缓存优先 → 玩得多的靠前；最终排序同档按游玩时长
5. 右键菜单：打开安装目录 / 打开存档目录 / 复制 AppID / 重新探测 / 存档管理
"""

import json
import os
import sys
import time
import tkinter as tk
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import appinfo, steam, storedata, ui, widgets  # noqa: E402
from sat import heybox  # noqa: E402

# 自动化测试里不要因为「Steam 没启动」弹模态框把脚本卡住
steam.is_steam_running = lambda: True

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
errors = []


def check(name, cond, extra=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{('  ' + extra) if extra else ''}")
    if not cond:
        errors.append(name)


# --------------------------------------------------------------------------
print("\n1) 游戏名：Steam 给什么就显示什么")
check("中英混排标题通过校验", appinfo.looks_like_title("鬼武者 Way of the Sword"))
check("纯中文标题仍然通过", appinfo.looks_like_title("蟹蟹寻宝奇遇"))
check("描述性长句仍然被拒", not appinfo.looks_like_title("x" * 60 + "中文"))
check("英文前缀仍会剥掉", appinfo.split_prefixed("Palworld / 幻兽帕鲁")[1] == "幻兽帕鲁")

root = steam.find_steam_root()
names = appinfo.load_localized_names(root) if root else {}
got = appinfo.lookup(names, "Onimusha: Way of the Sword", "")
check("离线名保住了英文尾缀", got == "鬼武者 Way of the Sword", repr(got))

# --------------------------------------------------------------------------
print("\n2) 按钮：边框连续 + Element UI 配色")
top = tk.Tk()
top.withdraw()
btn = widgets.RoundedButton(top, text="主按钮", bg=ui.EL["primary"], fg="#ffffff",
                            hover_bg=ui.EL["primary_hover"], active_bg=ui.EL["primary_active"],
                            border=ui.EL["primary"], radius=6,
                            disabled_bg=ui.EL["disabled_bg"], disabled_fg=ui.EL["disabled_text"],
                            disabled_border=ui.EL["disabled_border"])
top.update_idletasks()
kinds = [btn.type(i) for i in btn.find_all()]
check("有边框时：1 个填充 + 4 条边 + 4 段圆弧 + 文字",
      kinds.count("polygon") == 1 and kinds.count("line") == 4
      and kinds.count("arc") == 4 and kinds.count("text") == 1, str(kinds))
check("填充是底色", btn.itemcget(btn.find_all()[0], "fill") == ui.EL["primary"])
check("边框是直线 + 圆弧画的（连续，不会断成虚线）",
      btn.itemcget(btn.find_all()[1], "fill") == ui.EL["primary"])

btn._hover = True
btn._draw()
check("悬停底色 = Element hover 色", btn.itemcget(btn.find_all()[0], "fill") == ui.EL["primary_hover"])
btn._hover, btn._pressed = False, True
btn._draw()
check("按下底色 = Element active 色", btn.itemcget(btn.find_all()[0], "fill") == ui.EL["primary_active"])
btn._pressed = False
btn.configure(state="disabled")
btn._draw()
check("禁用态变灰", btn.itemcget(btn.find_all()[0], "fill") == ui.EL["disabled_bg"])

plain = widgets.RoundedButton(top, text="无边框", bg="#1b2330", fg="#fff", border="")
top.update_idletasks()
check("无边框时不画描边", [plain.type(i) for i in plain.find_all()].count("arc") == 0)
top.destroy()      # 下面要新建 App（另一个 Tk 解释器），先销毁这个根窗口

# --------------------------------------------------------------------------
print("\n3) 游玩时长（localconfig.vdf）")
acct = steam.current_account(root) if root else None
table = steam.playtime_by_appid(root, acct.account_id) if (root and acct) else {}
check("读到了游玩时长", len(table) > 0, f"{len(table)} 个 appid")
top_played = sorted(table.items(), key=lambda kv: -kv[1][0])[:3]
print("     玩得最多的:", [(a, f"{m // 60}h") for a, (m, _l) in top_played])
games = steam.installed_games(steam.library_folders(root)) if root else []
hits = steam.apply_playtime(games, table)
check("时长填进了游戏对象", hits > 0, f"{hits}/{len(games)} 命中")

# --------------------------------------------------------------------------
print("\n4) 扫描顺序与排序")
class FakeStore:
    def __init__(self, cached):
        self.cached = set(cached)

    def get_probe(self, appid, language=""):
        return {"achievements": []} if appid in self.cached else None


class FakeAch:
    """假的成就对象，字段和 steamapi.Achievement 对齐，够 _game_row/render 用。"""

    def __init__(self, unlocked: bool):
        self.api_name = "ACH"
        self.display_name = "成就"
        self.title = "成就"
        self.description = ""
        self.hidden = False
        self.unlocked = unlocked
        self.selected = False
        self.unlock_time = 0
        self.unlock_time_text = ""
        self.icon_path = ""
        self.icon_hash = ""


def mk(appid, name, minutes, last, total=10, got=0, probed=True):
    g = steam.SteamGame(appid=appid, name=name, playtime_minutes=minutes, last_played=last)
    g.probed = probed
    g.achievements = [FakeAch(i < got) for i in range(total)]
    return g


a = mk(1, "Never Played", 0, 0)
b = mk(2, "Casual", 30, 100)
c = mk(3, "Main Game", 900, 200)
d = mk(4, "Cached But Idle", 0, 0)
order = [g.name for g in ui.order_for_scan([a, b, c, d], FakeStore({4}))]
check("有缓存的排最前、其余按时长降序",
      order == ["Cached But Idle", "Main Game", "Casual", "Never Played"], str(order))

same = [mk(10, "B Game", 0, 0, total=10, got=5), mk(11, "A Game", 600, 0, total=10, got=5)]
srt = [g.name for g in ui.sort_games(same)]
check("同完成度时玩得多的在前", srt == ["A Game", "B Game"], str(srt))
tools = [mk(228980, "Redistributables", 0, 0, total=0, got=0), mk(12, "Z", 0, 0)]
check("工具类仍然排最后",
      ui.sort_games(tools)[-1].appid == 228980)

# --------------------------------------------------------------------------
print("\n5) 右键菜单与后台持续探测")
original_scan = ui.App.scan_games
ui.App.scan_games = lambda self, force_risk=False: None   # 本组不扫库，只要一个能用的界面
app = ui.App(TOOL, scale=1.0)
# 注意：patch 要一直留到测试结束 —— bootstrap 是 after(60) 才跑的，
# 提前还原就等于真去扫库了（那样 _busy 会长时间为 True，队列测试全废）
app._on_games_scanned = lambda games: None   # 免得真扫描的结果盖掉测试数据


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


pump(1.5)
app.games = [mk(1623730, "Palworld", 600, 200), mk(999, "Manual Only", 0, 0)]
app.tree.delete(*app.tree.get_children())
app.games[0].install_path = os.path.join(TOOL, "sat")
app.games[0].localized_name = "幻兽帕鲁"
for g in app.games:
    app._insert_game(g)
app.current = app.games[0]
app.tree.identify_row = lambda _y: str(app.games[0].appid)

# 探测一律拦下来：本节不真的开子进程探成就
probes = []
app._probe_games = lambda targets, **kw: probes.append([g.appid for g in targets])

opened = []
app.open_game_dir = lambda g: opened.append(("dir", g.appid))
app.open_save_dir = lambda g: opened.append(("save", g.appid))
app.probe_game = lambda g, **k: opened.append(("probe", g.appid))
app.open_save_manager = lambda: opened.append(("manager", 0))
app.clipboard_append = lambda text: opened.append(("clip", text))

labels = []
captured = {}


def fake_popup(self, x=0, y=0):
    captured["menu"] = self
    labels.extend(it.get("label", "") for it in self.items if not it.get("separator"))
    return self


widgets.PopupMenu.popup = fake_popup
app._on_game_menu(SimpleNamespace(x=5, y=5, x_root=10, y_root=10))
print("     菜单项:", labels)
for want in ("打开安装目录", "打开存档目录", "重新探测成就", "存档管理"):
    check(f"菜单里有「{want}」", any(want in x for x in labels))
check("菜单里有复制 AppID", any("复制 AppID" in x for x in labels))

menu = captured.get("menu")
if menu is not None:
    for want in ("打开安装目录", "打开存档目录", "复制 AppID", "重新探测成就", "存档管理"):
        for item in menu.items:
            if item.get("separator") or not item.get("command"):
                continue
            if item.get("label", "").startswith(want):
                item["command"]()
                break
check("打开安装目录 → 调用了 open_game_dir", any(k == "dir" for k, _ in opened), str(opened))
check("打开存档目录 → 调用了 open_save_dir", any(k == "save" for k, _ in opened))
check("复制 AppID → 写进了剪贴板", any(k == "clip" for k, _ in opened))
check("重新探测成就 → 走了 probe_game", any(k == "probe" for k, _ in opened))
check("存档管理 → 打开了对话框", any(k == "manager" for k, _ in opened))
if menu is not None:
    menu.close()      # 别把菜单留到后面的用例里

# 后台持续探测队列：只挑玩过且没探测过的，先玩得最多的
probes.clear()
idle = mk(5, "Idle Game", 0, 0, probed=False)
played = mk(6, "Played Game", 120, 500, probed=False)
app.games = [idle, played, app.games[0]]
app._start_backfill_probe()
check("只挑玩过且未探测的游戏", probes == [[6]], str(probes))
check("没玩过的不进队列", app._backfill == [], str([g.appid for g in app._backfill]))

heavy = mk(9, "Heavy", 900, 2, probed=False)
casual = mk(8, "Casual", 60, 1, probed=False)
app.games = [casual, heavy]
probes.clear()
app._start_backfill_probe()
check("先探测玩得最多的", probes == [[9]], str(probes))
check("剩下的留在队列里", [g.appid for g in app._backfill] == [8],
      str([g.appid for g in app._backfill]))

# --------------------------------------------------------------------------
print("\n6) 本轮修的花屏 / 卡顿 / 滚动条 / 菜单 / 图标 / 语言缓存")

from sat import icons as icons_mod  # noqa: E402

# 6a 下拉菜单是自绘的深色弹出层（原生 tk.Menu 会带浅色边框）
menu = widgets.PopupMenu(app, [{"label": "全部", "command": None},
                               {"separator": True},
                               {"label": "未解锁", "enabled": False}],
                         bg=ui.EL["menu_bg"], border=ui.EL["menu_border"],
                         min_width=160)
app.update_idletasks()
check("下拉菜单是自绘 Toplevel（无系统边框）",
      isinstance(menu, tk.Toplevel) and menu.overrideredirect())
check("下拉菜单有圆角边框",
      [menu.canvas.type(i) for i in menu.canvas.find_all()].count("arc") == 4,
      str([menu.canvas.type(i) for i in menu.canvas.find_all()]))
menu.close()

# 菜单要能点外面关掉（overrideredirect + grab，光靠 FocusOut 关不掉）
menu.close()
menu2 = widgets.PopupMenu(app, [{"label": "A", "command": lambda: None}])
menu2.popup(10, 10)
app.update_idletasks()
menu2._on_outside_click(SimpleNamespace(x_root=10 + menu2._menu_w + 60, y_root=10))
check("点菜单外面能关掉", not menu2.winfo_exists())

# 存档表格：没有数据时不能还能滚
table = widgets.DataTable(
    app, [widgets.Column("name", "文件名", 140)], bg=ui.C["panel"], header_bg=ui.C["panel2"],
    border=ui.C["border"], text_color=ui.C["text"], muted=ui.C["muted"], sel_bg=ui.C["sel"],
    row_height=24, visible_rows=3)
table.pack()
app.update_idletasks()
table.set_rows([])
app.update_idletasks()
check("表格无数据时不显示滚动条", not table.vsb.winfo_ismapped())
table.canvas.yview_moveto(1.0)
app.update_idletasks()
check("表格无数据时滚不动（视口锁死在顶部）", table.canvas.yview()[0] == 0.0,
      str(table.canvas.yview()))
table.destroy()

# 6b 列表是纯 Canvas 画出来的，滚动不撕裂（没有子窗口）
big = [FakeAch(i % 3 == 0) for i in range(400)]
for i, ach in enumerate(big):
    ach.api_name = f"A{i}"
    ach.display_name = f"成就 {i}"
app.canvas.configure(width=600, height=400)
app.canvas.pack(fill="both", expand=True)
app.update_idletasks()
app.canvas.set_items(big)
app.update_idletasks()
kinds = [app.canvas.type(i) for i in app.canvas.find_all()]
check("400 行只画可见的十几行（每行约 23 个元素）",
      kinds.count("image") <= 12 and len(kinds) < 400,
      f"{len(kinds)} 个元素 / {kinds.count('image')} 行")
check("没有子窗口元素（不会撕裂）", "window" not in kinds, str(set(kinds)))
check("内容超高时显示滚动条", bool(app.canvas.vsb.winfo_ismapped()))
app.canvas.yview_moveto(0.5)          # 等价于把滑块拖到中间
app.update_idletasks()
top_mid = app.canvas.canvasy(0)
app.canvas.yview_moveto(0)
app.update_idletasks()
check("滚动条真的能滚（拖到中间 → 视口跟着走）", top_mid > 100,
      f"canvasy(0)={top_mid:.0f}")
app.canvas.yview_scroll(3, "units")
app.update_idletasks()
check("滚一格 = 一行高", abs(app.canvas.canvasy(0) - app.canvas.step() * 3) < 1,
      f"canvasy(0)={app.canvas.canvasy(0):.0f} step={app.canvas.step()}")
app.canvas.set_items(big)
app.update_idletasks()

app.canvas.set_items([FakeAch(True)] * 2)
app.update_idletasks()
check("内容不足时隐藏滚动条", not app.canvas.vsb.winfo_ismapped())

# 6c 点击同一个游戏不重载列表
app.games = [mk(1623730, "Palworld", 600, 200)]
game = app.games[0]
game.localized_name = "幻兽帕鲁"
app.current = game
app._rendered_appid = game.appid
renders = []
real_render = ui.App.render_achievements
ui.App.render_achievements = lambda self, keep_view=False: renders.append(1)
app.tree.delete(*app.tree.get_children())
app._insert_game(game)
app.tree.selection_set(str(game.appid))
app._on_select_game()
ui.App.render_achievements = real_render
check("重复点同一个游戏不重新渲染", renders == [], str(renders))

# 6g 右键：要像左键一样高亮那一行，并且菜单开着时右键别处要先关掉
app.games = [mk(1623730, "Palworld", 600, 200), mk(431960, "Wallpaper Engine", 0, 0)]
first, second = app.games
for g in app.games:
    g.localized_name = g.name
app.tree.delete(*app.tree.get_children())
for g in app.games:
    app._insert_game(g)
app.tree.identify_row = lambda _y: str(second.appid)
app._on_game_menu(SimpleNamespace(x=5, y=5, x_root=10, y_root=10))
check("右键会高亮对应的游戏", app.tree.selection() == (str(second.appid),),
      str(app.tree.selection()))

open_menus = [w for w in app.winfo_children()
              if isinstance(w, ui.widgets.PopupMenu) and w.winfo_exists()]
check("右键弹出的是一个菜单", len(open_menus) == 1,
      str([[i.get("label") for i in m.items][:2] for m in open_menus]))
if open_menus:
    menu3 = open_menus[0]
    menu3._on_outside_right(SimpleNamespace(x_root=5, y_root=5))
    check("菜单开着时右键别处会先关掉", not menu3.winfo_exists())

# 6h 手动添加：AppID 已经在列表里时，点「确定添加」应当直接关掉对话框
before = set(app.winfo_children())
app.open_manual_dialog()
app.update()
pump = lambda s: [app.update() or time.sleep(0.02) for _ in range(int(s / 0.02))]
pump(0.4)
dialog2 = next((w for w in app.winfo_children()
                if isinstance(w, tk.Toplevel) and w not in before), None)
if dialog2 is None:
    check("手动添加对话框能打开", False)
else:
    fields, buttons = [], {}

    def collect(w):
        for child in w.winfo_children():
            if isinstance(child, tk.Entry):
                fields.append(child)
            if isinstance(child, widgets.RoundedButton):
                try:
                    buttons[child.cget("text")] = child
                except tk.TclError:
                    pass
            collect(child)

    collect(dialog2)
    target_appid = str(app.games[0].appid)
    fields[0].delete(0, "end")
    fields[0].insert(0, target_appid)
    app.update()
    if "确定添加" in buttons:
        buttons["确定添加"].invoke()
        pump(0.4)
        check("已在列表里的 AppID 会直接关闭对话框", not dialog2.winfo_exists(),
              "对话框还在")
    else:
        check("手动添加对话框有「确定添加」按钮", False, str(list(buttons)))

# 6d 图标：本地有就直接用，没有且离线时静默返回
store = icons_mod.IconStore(TOOL)
own = os.path.join(store.dir, "1623730", "deadbeef.png")
os.makedirs(os.path.dirname(own), exist_ok=True)
with open(own, "wb") as fh:
    fh.write(b"\x89PNG\r\n\x1a\n")
check("本地已有的图标能直接命中", store.local_path(1623730, "deadbeef.jpg") == own)
check("未知图标离线返回空（不抛异常）",
      icons_mod.IconStore(TOOL).fetch(999999, "ffffffffffffffffffff") == "")
check("CDN 地址拼得对",
      icons_mod.icon_url(1623730, "abc123.jpg").endswith("/1623730/abc123.jpg"))
os.remove(own)

# 6i 详情页大图：地址拼装 + 本地缓存命中（本地只有 32x32 小图标时才去下载）
check("详情页大图地址拼得对",
      icons_mod.CAPSULE_URLS[0].format(appid=2638890).endswith(
          "/steam/apps/2638890/library_600x900.jpg"))
store2 = icons_mod.IconStore(TOOL)
cap = os.path.join(store2.dir, "2638890", "capsule.png")
os.makedirs(os.path.dirname(cap), exist_ok=True)
with open(cap, "wb") as fh:
    fh.write(b"\x89PNG\r\n\x1a\n")
check("已下好的详情大图能被找到", store2.capsule_path(2638890) == cap)
os.remove(cap)
check("没有缓存时返回空（不会去下载）", store2.capsule_path(2638890) == "")

# 6j 小黑盒：中文名兜底 + 图床地址（价格功能已下线，只留这两样）
HB = {"status": "ok", "result": {"name": "幻兽帕鲁",
                                 "topic_detail": {"pic_url": "https://img.example/a.png"}}}
detail = heybox.parse_detail(HB)
check("小黑盒：拿到中文名", detail.get("name") == "幻兽帕鲁", str(detail.get("name")))
check("小黑盒：拿到图床地址（详情大图兜底用）",
      detail.get("image") == "https://img.example/a.png", str(detail.get("image")))
check("接口挂了也不炸（空响应 → 空字典）", heybox.parse_detail({}) == {})
check("字段缺失就返回空", heybox.parse_detail({"result": {}}) == {})

# 6l Steam httpcache 里的图标带容器头，要能切出真正的图片再解码
from sat import gdiimage  # noqa: E402

container = (b"\x02\x00\x00\x00\x1d\x81\xac\x12\x00\x00\x00\x00"
             b"https://cdn.steamstatic.com/x.jpg\x00\x00\x00"
             b"\xff\xd8\xff\xe0JPEGBODY")
check("能从 Steam 缓存容器里切出图片",
      gdiimage.embedded_image(container) == b"\xff\xd8\xff\xe0JPEGBODY")
check("PNG 容器头也能切",
      gdiimage.embedded_image(b"\x02\x00\x00\x00abcd\x89PNG\r\n\x1a\nPNGBODY")
      == b"\x89PNG\r\n\x1a\nPNGBODY")
check("裸图片原样返回",
      gdiimage.embedded_image(b"\x89PNG\r\n\x1a\nBARE") == b"\x89PNG\r\n\x1a\nBARE")
check("没有图片魔数就返回 None", gdiimage.embedded_image(b"not an image") is None)

# 6m 云备份：密钥只存在环境变量里（DPAPI 加密），签名头不出现 SecretKey
from sat import cloud as cloud_mod  # noqa: E402
from sat import secure as secure_mod  # noqa: E402

os.environ["SAT_CLOUD_ALIYUN"] = json.dumps({
    "access_key_id": "AKTEST", "access_key_secret": "SKTEST",
    "bucket": "mybucket", "endpoint": "oss-cn-hangzhou.aliyuncs.com"})
check("环境变量里的密钥能读到（兼容明文 JSON）",
      secure_mod.load_secret("aliyun").get("bucket") == "mybucket")
check("必填项齐全后不再提示缺参数", cloud_mod.describe_missing("aliyun") == [])
_aliyun = cloud_mod.get_client("aliyun")
_head = _aliyun._headers("PUT", "k.zip", "", "application/zip")
check("签名头里不出现 SecretKey", "SKTEST" not in _head["Authorization"], _head["Authorization"])
check("签名头格式是 OSS <AK>:<签名>", _head["Authorization"].startswith("OSS AKTEST:"))
check("远端路径按游戏名分层",
      cloud_mod.cloud_key("幻兽帕鲁", "b1", "P") == "P/幻兽帕鲁/b1.zip")
check("游戏名里的非法字符会被替换",
      cloud_mod.cloud_key('a/b:c', "b1", "P") == "P/a_b_c/b1.zip")
check("脱敏显示不泄露完整密钥", secure_mod.mask("LTAI5tQexample1234") == "LTAI******1234")
check("密钥只从环境变量来（不读程序配置文件）",
      "SKTEST" not in json.dumps(ui.C, ensure_ascii=False))
os.environ.pop("SAT_CLOUD_ALIYUN", None)

# 6e 探测缓存带语言：旧缓存（没 lang）作废，中文缓存命中
app.store.cache["999001"] = {"achievements": [{"api_name": "X"}]}
app.store.cache["999002"] = {"lang": "schinese", "achievements": [{"api_name": "Y"}]}
check("没有 lang 的旧缓存作废", app.store.get_probe(999001, "schinese") is None)
check("中文缓存正常命中", app.store.get_probe(999002, "schinese") is not None)
check("其它语言的缓存作废", app.store.get_probe(999002, "koreana") is None)
app.store.cache.pop("999001", None)
app.store.cache.pop("999002", None)

# 6f 对话框要摆在主窗口正中间
app.update_idletasks()
app.show_risk_help()
app.update_idletasks()
dialog = next((w for w in app.winfo_children()
               if isinstance(w, tk.Toplevel) and w.title() == "风险说明"), None)
if dialog is None:
    check("风险说明能弹出来", False)
else:
    size, _x, _y = dialog.geometry().split("+")
    width, height = (int(v) for v in size.split("x"))
    x, y = dialog.winfo_x(), dialog.winfo_y()
    sw, sh = dialog.winfo_screenwidth(), dialog.winfo_screenheight()
    want_x, want_y = (sw - width) // 2, (sh - height) // 2
    print(f"     风险说明位置 ({x},{y})，屏幕居中期望 ({want_x},{want_y})")
    check("风险说明弹在屏幕正中", abs(x - want_x) <= 12 and abs(y - want_y) <= 40)
    dialog.destroy()

app.after(200, app.quit)
app.mainloop()

print("\n---- 定向测试结果 ----")
if errors:
    for name in errors:
        print("FAIL:", name)
    sys.exit(1)
print("本轮改动功能测试通过")
