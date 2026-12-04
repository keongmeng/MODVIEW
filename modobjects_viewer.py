# -*- coding: utf-8 -*-
"""modobjects.xml 查看器（Blitzkrieg / Mission Kursk）

功能：
  · 从游戏 mod 的 *.pak（实为 ZIP）里读 modobjects.xml
  · 清洗行首误写的 '-' 删除标记（21CC 的参考文件里没有这些标记）
  · 校验每条 path 指向的资源在 pak 里是否真的存在
  · 图形界面：搜索 / 按 type、game_type 筛选 / 详情 / 复制路径

只依赖标准库。Python 3.8+。
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import zipfile
import xml.etree.ElementTree as ET


def _setup_dpi():
    """必须在 import tkinter 之前调用，否则 Windows 会把窗口位图拉伸，界面发糊。"""
    scale = 1.0
    if sys.platform != "win32":
        return scale
    try:
        import ctypes
        # Win10 1703+：每显示器 DPI 感知（v2），返回缩放比例
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass
        hdc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if dpi and dpi > 0:
            scale = dpi / 96.0
    except Exception:  # noqa: BLE001
        pass
    return scale


DPI_SCALE = _setup_dpi()

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

DEFAULT_DIR = r"F:\闪电战 MK+IF+CW（1940～1990）\Run\mods\Mission Kursk\Data"

# 字体/尺寸统一按 DPI 放大，避免清晰但过小
def F(size, bold=False):
    # DPI-aware 后 Windows 按物理像素渲染，字体不再额外放大
    return ("Microsoft YaHei UI", max(8, int(size)), "bold" if bold else "normal")

def PX(v):
    return max(1, int(round(v * DPI_SCALE)))


# ---------------------------------------------------------------- 数据层
def _strip_dash(text):
    """先去 XML 注释，再清每行行首误写的 '-' 标记。

    顺序不能反：先清 '-' 会把注释结束符 '-->' 削成 '->'，
    注释闭合失败，会把后面几十条 item 一起吞掉。
    """
    clean = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = [re.sub(r"^\s*-[\s]*", "", ln) for ln in clean.splitlines()]
    return "\n".join(lines)


def validate_xml(text, label="XML"):
    """直接解析原始文本，返回 (ok, 消息)。失败时带行号和附近内容。"""
    try:
        ET.fromstring(text)
        return True, "%s 语法正常" % label
    except ET.ParseError as exc:
        line, col = getattr(exc, "position", (0, 0))
        lines = text.splitlines()
        snippet = lines[line - 1].strip()[:120] if 0 < line <= len(lines) else ""
        return False, "%s 第 %d 行第 %d 列：%s\n附近：%s" % (
            label, line, col, exc, snippet)


def check_modobjects(text, label="modobjects.xml"):
    """语法 + 语义校验。

    返回 (语法ok, 语法消息, 问题列表)。
    pak 里那份的 '-' 标记其实是合法 XML 文本，只有语义检查才能发现。
    """
    ok, msg = validate_xml(text, label)
    problems = []
    if not ok:
        return False, msg, [msg]

    dash = len(re.findall(r"^\s*-", text, flags=re.M))
    if dash:
        problems.append("行首误写的 '-' 标记 %d 处（会被当成文本节点）" % dash)

    root = ET.fromstring(text)
    items = root.findall(".//item")
    empties = 0
    names = []
    for i, it in enumerate(items, 1):
        vals = {}
        for k in ("name", "type", "game_type", "path"):
            el = it.find(k)
            v = (el.text or "").strip() if el is not None else ""
            vals[k] = v
            if el is None or not v:
                empties += 1
        names.append(vals["name"])
    if empties:
        problems.append("空字段 %d 个" % empties)

    seen = {}
    for n in names:
        seen[n] = seen.get(n, 0) + 1
    dup = {k: v for k, v in seen.items() if v > 1 and k}
    if dup:
        problems.append("重复 name %d 个（如 %s）" % (
            len(dup), ", ".join(list(dup)[:3])))

    problems.append("item 共 %d 条" % len(items))
    return True, msg, problems


def parse_modobjects(text):
    """返回 item 列表：{name, type, game_type, path}。"""
    root = ET.fromstring(_strip_dash(text))
    out = []
    for it in root.findall(".//item"):
        row = {}
        for tag in ("name", "type", "game_type", "path"):
            el = it.find(tag)
            row[tag] = (el.text or "").strip() if el is not None else ""
        out.append(row)
    return out


class PakIndex(object):
    """6 个 pak 的文件名索引（只读，不解压）。"""

    def __init__(self, folder):
        self.folder = folder
        self.paks = []         # [(路径, ZipFile)]
        self.names = set()     # 小写、正斜杠的完整条目名
        self.dirs = set()      # 小写、正斜杠的目录前缀
        self.owner = {}        # 小写路径 -> 所属 pak 路径（用于直接用压缩软件打开）

    def load(self):
        self.close()
        paks = sorted(
            os.path.join(self.folder, f)
            for f in os.listdir(self.folder) if f.lower().endswith(".pak")
        )
        for p in paks:
            try:
                z = zipfile.ZipFile(p)
            except Exception:
                continue
            self.paks.append((p, z))
            for n in z.namelist():
                k = n.replace("\\", "/").lower()
                self.names.add(k)
                self.owner[k] = p
                parts = k.split("/")
                for i in range(1, len(parts)):
                    d = "/".join(parts[:i])
                    self.dirs.add(d)
                    self.owner.setdefault(d, p)

    def close(self):
        for _p, z in self.paks:
            try:
                z.close()
            except Exception:
                pass
        self.paks = []
        self.names = set()
        self.dirs = set()
        self.owner = {}

    def read(self, member):
        for _p, z in self.paks:
            try:
                return z.read(member)
            except KeyError:
                pass
            except Exception:
                return None
        return None

    def check_path(self, path):
        """返回 (exists, 示例条目)。用 dirs 集合做 O(1) 查询。"""
        if not path:
            return False, ""
        base = path.replace("\\", "/").lower().strip("/")
        if base in self.dirs:
            sample = base + "/"
            for n in self.names:
                if n.startswith(base + "/"):
                    sample = n
                    break
            return True, sample
        if base in self.names:
            return True, base
        for suffix in (".mod", ".xml", ".dds", ".san"):
            if base + suffix in self.names:
                return True, base + suffix
        return False, ""

    def find_pak(self, path):
        """返回 path 所属的 pak 文件路径（找不到返回 None）。"""
        base = path.replace("\\", "/").lower().strip("/")
        if not base:
            return None
        pak = self.owner.get(base)
        if pak:
            return pak
        # 目录可能只登记了更长的子路径，逐级往上找
        parts = base.split("/")
        for i in range(len(parts) - 1, 0, -1):
            pak = self.owner.get("/".join(parts[:i]))
            if pak:
                return pak
        return None


# ---------------------------------------------------------------- GUI
class Viewer(tk.Tk):
    def __init__(self):
        tk.Tk.__init__(self)
        self.title("modobjects.xml 查看器")
        self.geometry("1180x720+60+40")
        self.minsize(820, 520)
        # DPI-aware 下 geometry 用物理像素；居中显示避免跑到屏幕角落
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w = min(1180, sw - 40)
        h = min(720, sh - 60)
        self.geometry("{}x{}+{}+{}".format(w, h, (sw - w) // 2, (sh - h) // 2))
        self.lift()

        self.dir_var = tk.StringVar(value=DEFAULT_DIR)
        self.search_var = tk.StringVar()
        self.type_var = tk.StringVar(value="全部")
        self.gt_var = tk.StringVar(value="全部")
        self.only_exists = tk.BooleanVar(value=False)
        self.rows = []
        self.view_rows = []
        self.index = None
        self.loading = False
        self._xml_root = None
        self.dirty = False
        self.sort_col = None      # 当前排序列
        self.sort_desc = False
        self._iid_row = {}        # iid -> row，多选/排序后靠它定位

        self._build_ui()
        self.search_var.trace("w", lambda *_a: self.refresh())
        self.type_var.trace("w", lambda *_a: self.refresh())
        self.gt_var.trace("w", lambda *_a: self.refresh())
        self.only_exists.trace("w", lambda *_a: self.refresh())
        self.after(200, lambda: self.load_dir(DEFAULT_DIR))

    def _build_ui(self):
        style = ttk.Style(self)
        base = 9
        style.configure("Treeview", font=("Consolas", base),
                        rowheight=22)
        style.configure("Treeview.Heading", font=F(9, True))
        style.configure("TCombobox", font=("Consolas", base))
        top = tk.Frame(self)
        top.pack(side="top", fill="x", padx=8, pady=(8, 4))

        tk.Label(top, text="数据目录:").pack(side="left")
        self.ent_dir = tk.Entry(top, textvariable=self.dir_var, width=64,
                                font=("Consolas", 9))
        self.ent_dir.pack(side="left", padx=(4, 4), fill="x", expand=True)
        tk.Button(top, text="浏览…", command=self.pick_dir).pack(side="left")
        tk.Button(top, text="重新加载", command=self.reload).pack(side="left", padx=(6, 0))

        bar = tk.Frame(self)
        bar.pack(side="top", fill="x", padx=8, pady=4)
        tk.Label(bar, text="搜索:").pack(side="left")
        tk.Entry(bar, textvariable=self.search_var, width=34,
                 font=("Consolas", 9)).pack(side="left", padx=(4, 10))
        tk.Label(bar, text="type:").pack(side="left")
        self.cb_type = ttk.Combobox(bar, textvariable=self.type_var,
                                    values=["全部"], state="readonly", width=10)
        self.cb_type.pack(side="left", padx=(2, 10))
        tk.Label(bar, text="game_type:").pack(side="left")
        self.cb_gt = ttk.Combobox(bar, textvariable=self.gt_var,
                                  values=["全部"], state="readonly", width=12)
        self.cb_gt.pack(side="left", padx=(2, 10))
        tk.Checkbutton(bar, text="只看 exists", variable=self.only_exists).pack(side="left")

        # 选择辅助（像资源管理器那样多选/隔行选）
        sel_bar = tk.Frame(self)
        sel_bar.pack(side="top", fill="x", padx=8, pady=(0, 4))
        tk.Label(sel_bar, text="选择:", font=F(9)).pack(side="left", padx=(0, 4))
        for txt, cmd in (("全选", self.sel_all), ("反选", self.sel_invert),
                         ("奇数行", lambda: self.sel_parity(1)),
                         ("偶数行", lambda: self.sel_parity(0)),
                         ("清除", self.sel_clear)):
            tk.Button(sel_bar, text=txt, command=cmd, font=F(8)).pack(
                side="left", padx=(0, 4))
        self.lb_sel = tk.Label(sel_bar, text="已选 0 条", font=F(8), fg="#555555")
        self.lb_sel.pack(side="left", padx=(10, 0))
        tk.Button(sel_bar, text="批量删除", command=self.delete_selected,
                  font=F(8), fg="#a00").pack(side="right")

        body = tk.Frame(self)
        body.pack(side="top", fill="both", expand=True, padx=8, pady=4)

        left = tk.Frame(body, width=760)
        left.pack(side="left", fill="both", expand=True)
        cols = ("name", "type", "gt", "path", "exists")
        self.tree = ttk.Treeview(left, columns=cols, show="headings",
                                 selectmode="extended")
        for c, t, w in (("name", "名称", 220), ("type", "类型", 70),
                        ("gt", "game_type", 90), ("path", "路径", 380),
                        ("exists", "exists", 60)):
            self.tree.heading(c, text=t, command=lambda _c=c: self.sort_by(_c))
            self.tree.column(c, width=w, anchor="w",
                             stretch=(c == "path"))
        vs = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.bind("<Double-Button-1>", self.open_in_archiver)

        right = tk.LabelFrame(body, text="详情", width=330)
        right.pack(side="right", fill="y", padx=(8, 0))
        right.pack_propagate(False)
        self.edits = {}
        self.detail = {}
        for k, label in (("name", "name"), ("type", "type"),
                         ("game_type", "game_type"), ("path", "path")):
            tk.Label(right, text=label + ":", anchor="w",
                     font=F(9, True)).pack(fill="x", padx=8, pady=(8, 0))
            v = tk.Entry(right, font=("Consolas", 9))
            v.pack(fill="x", padx=8)
            self.edits[k] = v
        for k, label in (("exists", "exists"), ("sample", "匹配条目")):
            tk.Label(right, text=label + ":", anchor="w",
                     font=F(9, True)).pack(fill="x", padx=8, pady=(8, 0))
            v = tk.Label(right, text="", anchor="w", justify="left", wraplength=300,
                         font=("Consolas", max(8, PX(9))), fg="#222222")
            v.pack(fill="x", padx=8)
            self.detail[k] = v

        # 编辑区（照 .mod 编辑器：应用 -> dirty -> 保存）
        tk.Label(right, text="编辑（改完点应用）:", anchor="w",
                 font=F(9, True)).pack(fill="x", padx=8, pady=(12, 2))
        eb = tk.Frame(right)
        eb.pack(fill="x", padx=8)
        tk.Button(eb, text="应用", width=6, command=self.apply_edit).pack(side="left")
        tk.Button(eb, text="新增", width=6, command=self.add_item).pack(side="left", padx=(4, 0))
        tk.Button(eb, text="删除", width=6, command=self.delete_item).pack(side="left", padx=(4, 0))
        tk.Button(right, text="校验 XML 语法", command=self.check_xml).pack(
            fill="x", padx=8, pady=(6, 2))
        tk.Button(right, text="保存为独立文件…", command=self.save_xml).pack(
            fill="x", padx=8, pady=(2, 2))
        tk.Button(right, text="用压缩软件打开所在 pak",
                  command=self.open_in_archiver).pack(fill="x", padx=8, pady=(6, 2))
        tk.Button(right, text="复制 path", command=self.copy_path).pack(
            fill="x", padx=8, pady=(0, 4))

        self.status = tk.Label(self, text="就绪", anchor="w",
                               font=F(9))
        self.status.pack(side="bottom", fill="x", padx=8, pady=4)

    # ------------------------------------------------------------ 数据
    def pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or DEFAULT_DIR,
                                    title="选择含 *.pak 的 Data 目录")
        if d:
            self.dir_var.set(d)
            self.load_dir(d)

    def reload(self):
        self.load_dir(self.dir_var.get())

    def load_dir(self, folder):
        if self.loading or not os.path.isdir(folder):
            return
        self.loading = True
        self.status.config(text="正在扫描 pak…")
        self.update_idletasks()

        def work():
            try:
                idx = PakIndex(folder)
                idx.load()
                data = idx.read("modobjects.xml")
                if not data:
                    return folder, None, "没有找到 modobjects.xml"
                text = data.decode("utf-8-sig", "ignore")
                raw_ok, raw_msg = validate_xml(text, "pak 内 modobjects.xml")
                clean = _strip_dash(text)
                xml_root = ET.fromstring(clean)
                rows = parse_modobjects(text)
                # 每个 row 绑到真实的 <item> 元素，编辑时改元素而不是改 dict
                elements = xml_root.findall(".//item")
                for r, el in zip(rows, elements):
                    r["_el"] = el
                dash = len(re.findall(r"^\s*-", text, flags=re.M))
                for r in rows:
                    ok, sample = idx.check_path(r["path"])
                    r["exists"] = ok
                    r["sample"] = sample
                return folder, (idx, rows, xml_root, dash, raw_ok, raw_msg), None
            except Exception as exc:  # noqa: BLE001
                return folder, None, str(exc)

        def done(folder, result, err):
            self.loading = False
            if err:
                messagebox.showerror("读取失败", err)
                self.status.config(text="失败: " + err)
                return
            idx, rows, xml_root, dash, raw_ok, raw_msg = result
            self.index = idx
            self.rows = rows
            self._xml_root = xml_root
            self.dirty = False
            self.raw_xml_ok = raw_ok
            self.raw_xml_msg = raw_msg
            types = sorted({r["type"] for r in rows if r["type"]})
            gts = sorted({r["game_type"] for r in rows if r["game_type"]})
            self.cb_type.configure(values=["全部"] + types)
            self.cb_gt.configure(values=["全部"] + gts)
            self.status.config(text="%s | %d 条 | exists %d 条 | 原文件语法：%s（清洗 '-' %d 行）"
                               % (folder, len(rows),
                                  sum(1 for r in rows if r["exists"]),
                                  "正常" if raw_ok else "有错", dash))
            self.refresh()

        def run():
            result = work()
            self.after(0, lambda: done(*result))

        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        q = self.search_var.get().strip().lower()
        typ = self.type_var.get()
        gt = self.gt_var.get()
        oe = self.only_exists.get()
        out = []
        for r in self.rows:
            if oe and not r["exists"]:
                continue
            if typ != "全部" and r["type"] != typ:
                continue
            if gt != "全部" and r["game_type"] != gt:
                continue
            if q and q not in r["name"].lower() and q not in r["path"].lower():
                continue
            out.append(r)

        # 表头排序
        if self.sort_col:
            keymap = {"name": "name", "type": "type", "gt": "game_type",
                      "path": "path", "exists": "exists"}
            k = keymap.get(self.sort_col, "name")
            if k == "exists":
                out.sort(key=lambda r: bool(r.get("exists")), reverse=self.sort_desc)
            else:
                out.sort(key=lambda r: (r.get(k) or "").lower(), reverse=self.sort_desc)

        # 记住原来的选中项（按 row 对象），重建后恢复
        keep = {id(r) for r in self._selected_rows()}
        self.view_rows = out
        self.tree.delete(*self.tree.get_children())
        self._iid_row = {}
        for r in out:
            iid = self.tree.insert("", "end", values=(
                r["name"], r["type"], r["game_type"], r["path"],
                "是" if r["exists"] else "否"))
            self._iid_row[iid] = r
            if not r["exists"]:
                self.tree.item(iid, tags=("missing",))
            if id(r) in keep:
                self.tree.selection_add(iid)
        self.tree.tag_configure("missing", foreground="#c0392b")
        self._update_sel_label()
        self.status.config(text=self.status.cget("text").split(" | 显示")[0]
                           + " | 显示 %d 条" % len(out))

    def _selected_rows(self):
        return [self._iid_row[iid] for iid in self.tree.selection()
                if iid in self._iid_row]

    def _update_sel_label(self):
        n = len(self.tree.selection())
        if hasattr(self, "lb_sel"):
            self.lb_sel.config(text="已选 %d 条" % n)

    def sort_by(self, col):
        """点表头：同列切换升降序，换列则重置为升序。"""
        if self.sort_col == col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col, self.sort_desc = col, False
        for c, t in (("name", "名称"), ("type", "类型"), ("gt", "game_type"),
                     ("path", "路径"), ("exists", "exists")):
            arrow = ""
            if c == self.sort_col:
                arrow = " ▼" if self.sort_desc else " ▲"
            self.tree.heading(c, text=t + arrow)
        self.refresh()

    def sel_all(self):
        self.tree.selection_set(self.tree.get_children(""))
        self._update_sel_label()
        self.on_select()

    def sel_clear(self):
        self.tree.selection_remove(*self.tree.selection())
        self._update_sel_label()

    def sel_invert(self):
        cur = set(self.tree.selection())
        self.tree.selection_set([i for i in self.tree.get_children("") if i not in cur])
        self._update_sel_label()
        self.on_select()

    def sel_parity(self, odd):
        """按当前显示顺序选奇数行/偶数行（隔行选）。"""
        kids = self.tree.get_children("")
        self.tree.selection_set([k for i, k in enumerate(kids)
                                 if (i % 2 == 0) == bool(odd)])
        self._update_sel_label()
        self.on_select()

    def on_select(self, _evt=None):
        self._update_sel_label()
        rows = self._selected_rows()
        if not rows:
            return
        r = rows[0]
        for k in ("name", "type", "game_type", "path"):
            self.edits[k].delete(0, "end")
            self.edits[k].insert(0, r[k])
        self.detail["exists"].config(text="是" if r["exists"] else "否")
        self.detail["sample"].config(text=r.get("sample") or "—")
        if len(rows) > 1:
            self.status.config(text="已选 %d 条（详情显示第一条）" % len(rows))

    # ------------------------------------------------------------ 编辑
    def _mark_dirty(self):
        self.dirty = True
        self.title("modobjects.xml 查看器  * 已修改未保存")

    def _current_row(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self._iid_row.get(sel[0])

    def apply_edit(self):
        """把右侧字段写回 <item>。多选时批量应用到所有选中行。"""
        rows = self._selected_rows()
        if not rows:
            messagebox.showinfo("应用", "先在列表里选中一条。")
            return
        vals = {k: self.edits[k].get().strip()
                for k in ("name", "type", "game_type", "path")}
        if len(rows) > 1:
            if not messagebox.askyesno(
                    "批量应用",
                    "把右侧这组值应用到选中的 %d 条记录？" % len(rows)):
                return
        for r in rows:
            el = r.get("_el")
            if el is None:
                continue
            for k, val in vals.items():
                r[k] = val
                child = el.find(k)
                if child is None:
                    child = ET.SubElement(el, k)
                child.text = val
            ok, sample = (self.index.check_path(r["path"]) if self.index else (False, ""))
            r["exists"] = ok
            r["sample"] = sample
        self._mark_dirty()
        self.refresh()
        self.status.config(text="已应用修改到 %d 条（记得点保存）" % len(rows))

    def add_item(self):
        """新增一条空白 <item>，插到当前选中行后面。"""
        if self._xml_root is None:
            return
        obj = self._xml_root.find(".//Objects")
        if obj is None:
            messagebox.showerror("新增失败", "找不到 <Objects> 节点。")
            return
        el = ET.Element("item")
        for k in ("name", "type", "game_type", "path"):
            ET.SubElement(el, k).text = ""
        row = {"name": "", "type": "mesh", "game_type": "unit", "path": "",
               "exists": False, "sample": "", "_el": el}

        pos = len(self.rows)
        r = self._current_row()
        if r is not None and r in self.rows:
            pos = self.rows.index(r) + 1
        self.rows.insert(pos, row)

        children = list(obj)
        if r is not None and r.get("_el") in children:
            obj.insert(children.index(r["_el"]) + 1, el)
        else:
            obj.append(el)

        self._mark_dirty()
        self.refresh()
        # 选中新行
        for iid, rr in self._iid_row.items():
            if rr is row:
                self.tree.selection_set(iid)
                self.tree.see(iid)
                break
        self.status.config(text="已新增一条空记录，填好字段后点应用")

    def delete_item(self):
        self.delete_selected()

    def delete_selected(self):
        """删除所有选中行（支持多选）。"""
        rows = self._selected_rows()
        if not rows:
            return
        if len(rows) > 1:
            ok = messagebox.askyesno(
                "批量删除", "确定删除选中的 %d 条记录吗？" % len(rows))
        else:
            ok = messagebox.askyesno(
                "删除", "确定删除这条记录吗？\n\n" + (rows[0]["name"] or "(空名)"))
        if not ok:
            return
        for r in rows:
            el = r.get("_el")
            if el is not None:
                for parent in self._xml_root.iter():
                    if el in list(parent):
                        parent.remove(el)
                        break
            try:
                self.rows.remove(r)
            except ValueError:
                pass
        self._mark_dirty()
        self.refresh()
        self.status.config(text="已删除 %d 条（记得点保存）" % len(rows))

    def check_xml(self):
        """校验当前内存里的树（语法 + 语义）。"""
        if self._xml_root is None:
            messagebox.showinfo("校验", "还没有载入 XML。")
            return
        body = ET.tostring(self._xml_root, encoding="unicode")
        ok, msg, problems = check_modobjects(body, "当前编辑的 XML")
        text = msg + "\n\n" + "\n".join("· " + p for p in problems)
        if ok and not problems:
            messagebox.showinfo("校验通过", text)
        elif ok:
            messagebox.showwarning("语法正常，但有数据问题", text)
        else:
            messagebox.showerror("校验失败", text)
        self.status.config(text=("语法正常" if ok else "语法错误") + " | "
                           + "；".join(problems[:3]))

    def save_xml(self):
        """导出为独立文件：先校验 → 备份已存在文件 → 写回。"""
        if self._xml_root is None:
            messagebox.showinfo("保存", "还没有载入 XML。")
            return
        body = ET.tostring(self._xml_root, encoding="unicode")
        ok, msg, problems = check_modobjects(body, "当前编辑的 XML")
        if not ok:
            messagebox.showerror("保存取消", "XML 语法有误：\n\n" + msg)
            return
        real = [p for p in problems if not p.startswith("item 共")]
        if real and not messagebox.askyesno(
                "数据检查", "语法正常，但发现：\n\n" + "\n".join("· " + p for p in real)
                + "\n\n仍要保存吗？"):
            self.status.config(text="已取消保存")
            return
        default = os.path.join(os.path.dirname(self.dir_var.get().rstrip("\\/")),
                               "modobjects_edited.xml")
        try:
            path = filedialog.asksaveasfilename(
                title="保存编辑后的 modobjects.xml",
                initialdir=os.path.dirname(default), initialfile=os.path.basename(default),
                defaultextension=".xml",
                filetypes=[("XML 文件", "*.xml"), ("所有文件", "*.*")])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("另存为失败", str(exc))
            return
        if not path:
            return
        # 备份已存在的目标文件
        if os.path.exists(path):
            bak = path + ".bak"
            try:
                if not os.path.exists(bak):
                    shutil.copy2(path, bak)
            except Exception:  # noqa: BLE001
                pass
        try:
            text = '<?xml version="1.0"?>\n' + body.replace(" />", "/>") + "\n"
            with open(path, "w", encoding="utf-8", newline="\r\n") as fh:
                fh.write(text)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", str(exc))
            return
        self.dirty = False
        self.title("modobjects.xml 查看器")
        self.status.config(text="已保存: " + path)
        messagebox.showinfo("保存完成", path + "\n\n原 pak 未改动。")

    def copy_path(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self._iid_row.get(sel[0])
        self.clipboard_clear()
        self.clipboard_append(r["path"])
        self.status.config(text="已复制: " + r["path"])

    def open_in_archiver(self, _evt=None):
        """用系统安装的压缩软件打开这条 path 所在的 pak。"""
        sel = self.tree.selection()
        if not sel:
            return
        r = self._iid_row.get(sel[0])
        if self.index is None:
            return
        pak = self.index.find_pak(r["path"])
        if not pak or not os.path.isfile(pak):
            messagebox.showinfo("找不到 pak", "无法定位这条 path 所在的 pak。")
            return

        exe = _find_archiver()
        internal = r["path"].replace("\\", "/").strip("/")
        try:
            if exe:
                subprocess.Popen([exe, pak])
            else:
                os.startfile(pak)
            self.status.config(text="已用压缩软件打开: " + os.path.basename(pak)
                               + "  内部路径: " + internal)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))


def _find_archiver():
    """优先 7-Zip，其次 WinRAR / Bandizip；都没有就交给系统关联。"""
    candidates = [
        r"C:\Program Files\7-Zip\7zFM.exe",
        r"C:\Program Files (x86)\7-Zip\7zFM.exe",
        r"C:\Program Files\WinRAR\WinRAR.exe",
        r"C:\Program Files (x86)\WinRAR\WinRAR.exe",
        r"C:\Program Files\Bandizip\Bandizip.exe",
        r"C:\Program Files (x86)\Bandizip\Bandizip.exe",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def main():
    Viewer().mainloop()


if __name__ == "__main__":
    main()
