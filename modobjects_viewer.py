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
import subprocess
import sys
import threading
import zipfile
import xml.etree.ElementTree as ET

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

DEFAULT_DIR = r"F:\闪电战 MK+IF+CW（1940～1990）\Run\mods\Mission Kursk\Data"


# ---------------------------------------------------------------- 数据层
def _strip_dash(text):
    """先去 XML 注释，再清每行行首误写的 '-' 标记。

    顺序不能反：先清 '-' 会把注释结束符 '-->' 削成 '->'，
    注释闭合失败，会把后面几十条 item 一起吞掉。
    """
    clean = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = [re.sub(r"^\s*-[\s]*", "", ln) for ln in clean.splitlines()]
    return "\n".join(lines)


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

        self.dir_var = tk.StringVar(value=DEFAULT_DIR)
        self.search_var = tk.StringVar()
        self.type_var = tk.StringVar(value="全部")
        self.gt_var = tk.StringVar(value="全部")
        self.only_exists = tk.BooleanVar(value=False)
        self.rows = []
        self.view_rows = []
        self.index = None
        self.loading = False

        self._build_ui()
        self.search_var.trace("w", lambda *_a: self.refresh())
        self.type_var.trace("w", lambda *_a: self.refresh())
        self.gt_var.trace("w", lambda *_a: self.refresh())
        self.only_exists.trace("w", lambda *_a: self.refresh())
        self.after(200, lambda: self.load_dir(DEFAULT_DIR))

    def _build_ui(self):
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

        body = tk.Frame(self)
        body.pack(side="top", fill="both", expand=True, padx=8, pady=4)

        left = tk.Frame(body, width=760)
        left.pack(side="left", fill="both", expand=True)
        cols = ("name", "type", "gt", "path", "exists")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        for c, t, w in (("name", "名称", 220), ("type", "类型", 70),
                        ("gt", "game_type", 90), ("path", "路径", 380),
                        ("exists", "exists", 60)):
            self.tree.heading(c, text=t)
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
        self.detail = {}
        for k, label in (("name", "name"), ("type", "type"),
                         ("game_type", "game_type"), ("path", "path"),
                         ("exists", "exists"), ("sample", "匹配条目")):
            tk.Label(right, text=label + ":", anchor="w",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", padx=8,
                                                                   pady=(8, 0))
            v = tk.Label(right, text="", anchor="w", justify="left", wraplength=300,
                         font=("Consolas", 9), fg="#222222")
            v.pack(fill="x", padx=8)
            self.detail[k] = v
        tk.Button(right, text="用压缩软件打开所在 pak",
                  command=self.open_in_archiver).pack(fill="x", padx=8, pady=(16, 4))
        tk.Button(right, text="复制 path", command=self.copy_path).pack(
            fill="x", padx=8, pady=(0, 4))

        self.status = tk.Label(self, text="就绪", anchor="w",
                               font=("Microsoft YaHei UI", 9))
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
                rows = parse_modobjects(text)
                dash = len(re.findall(r"^\s*-", text, flags=re.M))
                for r in rows:
                    ok, sample = idx.check_path(r["path"])
                    r["exists"] = ok
                    r["sample"] = sample
                return folder, (idx, rows, dash), None
            except Exception as exc:  # noqa: BLE001
                return folder, None, str(exc)

        def done(folder, result, err):
            self.loading = False
            if err:
                messagebox.showerror("读取失败", err)
                self.status.config(text="失败: " + err)
                return
            idx, rows, dash = result
            self.index = idx
            self.rows = rows
            types = sorted({r["type"] for r in rows if r["type"]})
            gts = sorted({r["game_type"] for r in rows if r["game_type"]})
            self.cb_type.configure(values=["全部"] + types)
            self.cb_gt.configure(values=["全部"] + gts)
            self.status.config(text="%s | %d 条 | 清洗 '-' 标记 %d 行 | exists %d 条"
                               % (folder, len(rows), dash,
                                  sum(1 for r in rows if r["exists"])))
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
        self.view_rows = out
        self.tree.delete(*self.tree.get_children())
        for r in out:
            iid = self.tree.insert("", "end", values=(
                r["name"], r["type"], r["game_type"], r["path"],
                "是" if r["exists"] else "否"))
            if not r["exists"]:
                self.tree.item(iid, tags=("missing",))
        self.tree.tag_configure("missing", foreground="#c0392b")
        self.status.config(text=self.status.cget("text").split(" | 显示")[0]
                           + " | 显示 %d 条" % len(out))

    def on_select(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        r = self.view_rows[idx]
        for k in ("name", "type", "game_type", "path"):
            self.detail[k].config(text=r[k] or "—")
        self.detail["exists"].config(text="是" if r["exists"] else "否")
        self.detail["sample"].config(text=r.get("sample") or "—")

    def copy_path(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self.view_rows[self.tree.index(sel[0])]
        self.clipboard_clear()
        self.clipboard_append(r["path"])
        self.status.config(text="已复制: " + r["path"])

    def open_in_archiver(self, _evt=None):
        """用系统安装的压缩软件打开这条 path 所在的 pak。"""
        sel = self.tree.selection()
        if not sel:
            return
        r = self.view_rows[self.tree.index(sel[0])]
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
