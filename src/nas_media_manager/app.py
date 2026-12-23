"""NAS 媒体管理器 — 桌面客户端（PySide6）。

树状库：电影（系列分组）/ 剧集（剧 > 季 > 集）；右侧详情 + 海报。
操作：扫描（ffprobe + SQLite 缓存）、TMDB 元数据补全、字幕下载（双语>中文>英文）、删除（移入应用回收站）。
"""
from __future__ import annotations
import html as _html, json, os, shutil, sys, traceback
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import QThread, Qt, Signal, QSize
from PySide6.QtGui import QFont
from PySide6.QtGui import QPixmap, QIcon
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTreeWidget, QTreeWidgetItem, QLabel, QPushButton, QLineEdit, QDialog, QFormLayout,
    QMessageBox, QSplitter, QScrollArea, QFrame, QProgressBar, QStatusBar, QToolBar,
    QSizePolicy, QDialogButtonBox, QAbstractItemView)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nas_media_manager.scanner import (MediaItem, VIDEO_EXTS, build_item, parse_year, parse_title,
                                       series_key, extract_cn)
from nas_media_manager.db import LibraryDB
from nas_media_manager.metadata import MetadataEnricher
from nas_media_manager.subtitles import SubtitleDownloader

CONFIG_DIR = Path("~/.config/nas-media-manager").expanduser()
TRASH_DIR = Path("~/.local/share/nas-media-manager/trash").expanduser()
DEFAULT_SETTINGS = {"movies_root": "/mnt/NAS/Movies", "tv_root": "/mnt/NAS/TV Shows",
                    "tmdb_api_key": "", "omdb_api_key": "", "assrt_token": "",
                    "verify_subtitles": True, "auto_shift": True, "ai_fallback": True}

def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try: s.update(json.loads((CONFIG_DIR / "settings.json").read_text()))
    except Exception: pass
    return s

def save_settings(s: dict):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "settings.json").write_text(json.dumps(s, ensure_ascii=False, indent=2))

def fmt_size(n: int) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024: return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"

def fmt_duration(sec: float | None) -> str:
    if not sec: return "—"
    h, rem = divmod(int(sec), 3600); m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"

def poster_icon(path: str, w=48, h=68):
    if path and Path(path).is_file():
        pix = QPixmap(path)
        if not pix.isNull(): return QIcon(pix.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    return QIcon()

# ---------- 后台任务 ----------
class ScanWorker(QThread):
    progress = Signal(int, str); finished = Signal(list)
    def __init__(self, settings, db): super().__init__(); self.settings, self.db = settings, db; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def run(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        jobs, cached_items, n = [], [], 0
        for kind, root in (("movie", self.settings["movies_root"]), ("episode", self.settings["tv_root"])):
            rp = Path(root)
            if not rp.is_dir(): continue
            for dirpath, dirnames, filenames in os.walk(rp):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "$RECYCLE.BIN")
                for fn in sorted(filenames):
                    if Path(fn).suffix.lower() not in VIDEO_EXTS: continue
                    p = Path(dirpath) / fn; n += 1
                    try: cached = self.db.get(str(p), p.stat().st_size, p.stat().st_mtime)
                    except OSError: cached = None
                    if cached is not None:
                        cached_items.append(cached); continue
                    show, cn = "", None
                    if kind == "episode":
                        rel = p.relative_to(rp)
                        show = rel.parts[0] if len(rel.parts) > 1 else parse_title(p.stem, parse_year(p.stem))[0]
                        cn = extract_cn(rel.parts[0]) if len(rel.parts) > 1 else None
                    jobs.append((str(p), kind, show, cn))
        items = list(cached_items)
        def _build(args):
            path, kind, show, cn = args
            it = build_item(path, kind, show, cn); self.db.put(it); return it
        done = 0
        pool = ThreadPoolExecutor(max_workers=4)  # ffprobe 是子进程，4 线程并行探测
        try:
            for fut in as_completed([pool.submit(_build, j) for j in jobs]):
                if self.cancelled: break
                done += 1
                try: items.append(fut.result())
                except Exception: traceback.print_exc()
                self.progress.emit(done + len(cached_items), f"ffprobe {done}/{len(jobs)}")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        self.finished.emit(items)

class EnrichWorker(QThread):
    progress = Signal(str); finished = Signal(int)
    def __init__(self, settings, db, items): super().__init__(); self.settings, self.db, self.items = settings, db, items; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def run(self):
        en = MetadataEnricher(self.settings.get("tmdb_api_key", ""), self.settings.get("omdb_api_key", ""))
        done = 0
        for it in self.items:
            if self.cancelled: break
            self.progress.emit(f"补全: {Path(it.path).name[:60]}")
            try: en.enrich(it); self.db.put_enriched(it); done += 1
            except Exception: traceback.print_exc()
        self.finished.emit(done)

class SubtitleWorker(QThread):
    progress = Signal(str); finished = Signal(int, int)
    def __init__(self, settings, items): super().__init__(); self.settings, self.items = settings, items; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def run(self):
        dl = SubtitleDownloader(self.settings.get("assrt_token", ""), log=self.progress.emit,
                                verify=bool(self.settings.get("verify_subtitles", True)),
                                auto_shift=bool(self.settings.get("auto_shift", True)),
                                ai_fallback=bool(self.settings.get("ai_fallback", True)))
        ok = 0
        for it in self.items:
            if self.cancelled: break
            self.progress.emit(f"字幕: {Path(it.path).name[:60]}")
            try:
                self.progress.emit(f"  → {dl.download_for(it)}")
                ok += 1
            except Exception as e: self.progress.emit(f"  ✗ {e}")
        self.finished.emit(len(self.items), ok)

# ---------- 设置对话框 ----------
class SettingsDialog(QDialog):
    FIELDS = [("movies_root", "电影目录"), ("tv_root", "剧集目录"), ("tmdb_api_key", "TMDB API Key（可选）"),
              ("omdb_api_key", "OMDb API Key（可选）"), ("assrt_token", "assrt Token（2.assrt.net 注册后在用户面板查看；不填则仅用 zimuku.org）")]
    BOOL_FIELDS = [("verify_subtitles", "下载后验证同步"), ("auto_shift", "偏移可信时自动校准"), ("ai_fallback", "正则搜不到时用 8099 本地 AI 换词")]
    def __init__(self, parent, settings):
        super().__init__(parent); self.setWindowTitle("设置"); self.settings = dict(settings)
        form = QFormLayout(self); self.inputs = {}; self.checks = {}
        for key, label in self.FIELDS:
            e = QLineEdit(self.settings.get(key, ""))
            if "password" in key: e.setEchoMode(QLineEdit.EchoMode.Password)
            self.inputs[key] = e; form.addRow(label, e)
        for key, label in self.BOOL_FIELDS:
            cb = __import__("PySide6.QtWidgets").QtWidgets.QCheckBox(label)
            cb.setChecked(bool(self.settings.get(key, True)))
            self.checks[key] = cb; form.addRow("", cb)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept); btns.rejected.connect(self.reject)
        form.addRow(btns)
    def accept(self):
        for k, e in self.inputs.items(): self.settings[k] = e.text().strip()
        for k, cb in self.checks.items(): self.settings[k] = cb.isChecked()
        super().accept()

# ---------- 主窗口 ----------
class MainWindow(QMainWindow):
    COLUMNS = ["名称", "画质 / 编码", "音频", "大小", "评分", "字幕", "加入时间"]
    def __init__(self):
        super().__init__(); self.setWindowTitle("NAS 媒体库 — Kodi 管理"); self.resize(1500, 900)
        self.settings = load_settings(); self.db = LibraryDB(); self.items: list[MediaItem] = []
        self._workers: list[QThread] = []  # 在途后台任务：禁止销毁运行中的 QThread
        self._build_ui(); self._apply_style()
        self.statusBar().showMessage("就绪 — 点击「扫描」开始（首次会用 ffprobe 探测全部文件，结果存入缓存）")

    def _build_ui(self):
        toolbar = QToolBar("主工具栏"); self.addToolBar(toolbar)
        for label, slot in [("🔄 扫描 / 刷新", self.do_scan), ("⭐ 补全元数据", self.do_enrich),
                            ("💬 下载字幕", self.do_subtitles), ("🗑 删除", self.do_delete),
                            ("⚙ 设置", self.do_settings)]:
            b = toolbar.addAction(label); b.triggered.connect(slot)
        self.search = QLineEdit(); self.search.setPlaceholderText("搜索标题 / 文件名 / 路径…")
        self.search.textChanged.connect(self._rebuild_tree); toolbar.addWidget(self.search)
        self.progress = QProgressBar(); self.progress.setVisible(False); toolbar.addWidget(self.progress)

        split = QSplitter(Qt.Orientation.Horizontal); self.setCentralWidget(split)
        self.tree = QTreeWidget(); self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.header().setSectionResizeMode(0, __import__("PySide6.QtWidgets").QtWidgets.QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(2, __import__("PySide6.QtWidgets").QtWidgets.QHeaderView.ResizeToContents)
        self.tree.setIconSize(QSize(48, 68))
        self.tree.itemClicked.connect(self._on_select); self.tree.itemSelectionChanged.connect(self._on_select)
        self.tree.setAlternatingRowColors(True); split.addWidget(self.tree)
        self.detail = QWidget(); self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.addWidget(QLabel("← 选择左侧媒体查看详情"), alignment=Qt.AlignmentFlag.AlignCenter)
        split.addWidget(self.detail); split.setStretchFactor(0, 3); split.setStretchFactor(1, 2)

    def _apply_style(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #12161f; color: #e6e9f0; font-family: 'Noto Sans CJK SC', sans-serif; font-size: 13px; }
            QToolBar { background: #1a2030; border-bottom: 1px solid #2a3348; spacing: 8px; padding: 6px; }
            QToolButton { background: #232c42; color: #e6e9f0; border: 1px solid #33405e; border-radius: 6px; padding: 6px 12px; }
            QToolButton:hover { background: #2e3a58; }
            QTreeWidget { background: #171d2b; alternate-background-color: #1a2133; border: 1px solid #2a3348; border-radius: 8px; }
            QHeaderView::section { background: #232c42; color: #aeb9d0; border: none; padding: 6px; }
            QLineEdit { background: #1a2030; border: 1px solid #33405e; border-radius: 6px; padding: 6px 10px; }
            QLabel#posterTitle { font-size: 20px; font-weight: bold; }
            QLabel#meta { color: #aeb9d0; }
        """)

    # ---- 树构建 ----
    def _leaf(self, it: MediaItem) -> QTreeWidgetItem:
        row = QTreeWidgetItem([it.display_title,
            f"{it.resolution or ''} {it.video_codec.upper() if it.video_codec else ''} {it.pix_fmt or ''} {it.hdr or ''}".strip(),
            " / ".join(f"{a['codec'].upper() if a.get('codec') else ''} {a.get('channels','')} {a.get('language','')}".strip() for a in it.audio[:2]) or "—",
            fmt_size(it.size), f"★ {it.imdb_rating:.1f}" if it.imdb_rating else (f"RT {it.rt_score}%" if it.rt_score else "—"),
            "双语" if any(s.get("dual") for s in it.external_subs) else (f"{len(it.external_subs)} 个" if it.external_subs else "无"),
            it.added[:10] if it.added else "—"])
        row.setData(0, Qt.ItemDataRole.UserRole, it); row.setIcon(0, poster_icon(it.poster))
        return row

    def _group(self, parent, name, poster=""):
        it = QTreeWidgetItem([name]); it.setIcon(0, poster_icon(poster))
        it.setFont(0, QFont("", 13, QFont.Weight.Bold))
        if isinstance(parent, QTreeWidget):
            parent.addTopLevelItem(it)
        else:
            parent.addChild(it)
        return it

    def _rebuild_tree(self):
        q = self.search.text().strip().lower()
        self.tree.clear()
        def match(it): return not q or q in (it.title_en + " " + (it.title_cn or "") + " " + it.path).lower()
        movies = [i for i in self.items if i.kind == "movie" and match(i)]
        tv = [i for i in self.items if i.kind == "episode" and match(i)]
        mroot = self._group(self.tree, f"🎬 电影 ({len(movies)})")
        groups: dict[str, list] = {}
        for it in movies: groups.setdefault(series_key(it.title_en, it.title_cn, it.year), []).append(it)
        for key in sorted(groups):
            lst = sorted(groups[key], key=lambda x: (x.year or 0))
            if len(lst) >= 2:
                g = self._group(mroot, f"📁 {lst[0].title_en or key} 系列 ({len(lst)})", lst[0].poster)
                for it in lst: g.addChild(self._leaf(it))
            else:
                mroot.addChild(self._leaf(lst[0]))
        troot = self._group(self.tree, f"📺 剧集 ({len(tv)})")
        by_show: dict[str, list] = {}
        for it in tv: by_show.setdefault(it.show_name or "未知", []).append(it)
        for show in sorted(by_show):
            eps = sorted(by_show[show], key=lambda x: (x.season or 0, x.episode or 0, x.path))
            s_node = self._group(troot, f"{show} ({len(eps)} 集)", eps[0].poster)
            seasons: dict[int, list] = {}
            for it in eps: seasons.setdefault(it.season or 0, []).append(it)
            for sn in sorted(seasons):
                sn_node = self._group(s_node, f"第 {sn} 季" if sn else "未分季")
                for it in seasons[sn]: sn_node.addChild(self._leaf(it))
        self.tree.expandAll()
        self.statusBar().showMessage(f"电影 {len(movies)} · 剧集 {len(tv)} · 共 {len(self.items)} 个媒体文件")

    def _selected_items(self) -> list[MediaItem]:
        out = []
        for it in self.tree.selectedItems():
            v = it.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(v, MediaItem): out.append(v)
            else:  # 分组节点：展开全部子叶
                def walk(n):
                    for c in [n.child(i) for i in range(n.childCount())]:
                        v = c.data(0, Qt.ItemDataRole.UserRole)
                        if isinstance(v, MediaItem): out.append(v)
                        else: walk(c)
                walk(it)
        return out

    # ---- 详情 ----
    def _on_select(self):
        sel = self.tree.selectedItems()
        if not sel: return
        v = sel[0].data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(v, MediaItem): return
        it = v
        while self.detail_layout.count():
            w = self.detail_layout.takeAt(0).widget()
            if w: w.deleteLater()
        if it.poster and Path(it.poster).is_file():
            lbl = QLabel(); lbl.setPixmap(QPixmap(it.poster).scaled(300, 450, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); self.detail_layout.addWidget(lbl)
        t = QLabel(f"{it.title_cn or it.title_en or '—'}")
        if it.title_cn and it.title_en: t.setText(f"{it.title_cn} · {it.title_en}")
        t.setObjectName("posterTitle"); self.detail_layout.addWidget(t)
        meta = QLabel(f"{'剧集' if it.kind=='episode' else '电影'} · {it.year or '—'}"
                      f"{f' · S{it.season:02d}E{it.episode:02d}' if it.season and it.episode else ''}"
                      f" · {'★ ' + format(it.imdb_rating, '.1f') if it.imdb_rating else ''}"
                      f"{f' · RT {it.rt_score}%' if it.rt_score else ''}"
                      f"{' · 评分未知' if not it.imdb_rating and not it.rt_score else ''}"
                      f" · {fmt_duration(it.duration_sec)} · {fmt_size(it.size)}")
        meta.setObjectName("meta"); self.detail_layout.addWidget(meta)
        rows = [("视频", f"{it.video_codec} {it.video_profile} {it.resolution} {it.pix_fmt} {it.fps}fps {it.hdr}"),
                ("音频", "\n".join(f"{a.get('codec')} {a.get('channels')} {a.get('language') or ''} {a.get('bitrate','')}".strip() for a in it.audio) or "—"),
                ("文件", f"{Path(it.path).name}\n{it.path}"),
                ("加入时间", it.added[:16].replace("T", " ") if it.added else "—"),
                ("字幕", "\n".join(f"{s['label']} — {Path(s['path']).name}" for s in it.external_subs) or "无外部字幕"
                            + (f"\n内嵌: {', '.join(s.get('language','?') for s in it.embedded_subs)}" if it.embedded_subs else "")),
                ("类型", ", ".join(it.genres) or "—")]
        for k, val in rows:
            lab = QLabel(f"{k}：\n{val}"); lab.setObjectName("meta"); lab.setWordWrap(True)
            self.detail_layout.addWidget(lab)
        if it.overview or it.nfo_plot:
            p = QLabel(it.overview or it.nfo_plot); p.setObjectName("meta"); p.setWordWrap(True)
            self.detail_layout.addWidget(p)
        self.detail_layout.addStretch()

    # ---- 操作 ----
    def _busy(self, on: bool, msg=""):
        self.progress.setVisible(on)
        if on: self.progress.setRange(0, 0)
        if msg: self.statusBar().showMessage(msg)

    def _launch(self, worker: QThread) -> bool:
        """单任务互斥：已有任务在跑时拒绝新任务（重赋 self.worker 会销毁运行中的线程）。"""
        if any(w.isRunning() for w in self._workers):
            self.statusBar().showMessage("已有任务正在运行，请等待完成"); return False
        self._workers.append(worker)
        def _done(*_args, _w=worker):
            if _w in self._workers: self._workers.remove(_w)
            _w.deleteLater()
        worker.finished.connect(_done)
        worker.start(); return True

    def closeEvent(self, event):
        if self._workers:
            for w in list(self._workers):
                w.request_cancel()
            for w in list(self._workers):
                w.wait(15000)
            if any(w.isRunning() for w in self._workers):
                event.ignore()
                self.statusBar().showMessage("正在取消任务，请稍后再关闭…")
                return
        super().closeEvent(event)

    def do_scan(self):
        if not self._launch(ScanWorker(self.settings, self.db)): return
        self._busy(True, "正在扫描…")
        self.worker = self._workers[-1]
        self.worker.progress.connect(lambda n, p: self.statusBar().showMessage(f"已扫描 {n} 个文件… {Path(p).name[:50]}"))
        self.worker.finished.connect(self._on_scanned)

    def _on_scanned(self, items):
        self.items = items; self._busy(False); self._rebuild_tree()
        self.statusBar().showMessage(f"扫描完成：{len(items)} 个媒体文件")

    def do_enrich(self):
        sel = self._selected_items() or [i for i in self.items if not i.imdb_rating and not i.rt_score and not i.poster]
        if not sel: QMessageBox.information(self, "补全元数据", "无可补全项"); return
        wkr = EnrichWorker(self.settings, self.db, sel)
        if not self._launch(wkr): return
        self._busy(True, "正在补全元数据…（免 Key：烂番茄评分）")
        wkr.progress.connect(lambda m: self.statusBar().showMessage(m))
        wkr.finished.connect(lambda n: (self._busy(False), self._rebuild_tree(), self._on_select(),
                                                self.statusBar().showMessage(f"元数据补全完成：{n} 项")))

    def do_subtitles(self):
        sel = self._selected_items()
        if not sel: QMessageBox.information(self, "下载字幕", "请先在树中选择媒体（可多选、含分组）"); return
        wkr = SubtitleWorker(self.settings, sel)
        if not self._launch(wkr): return
        self._busy(True, "正在下载字幕…")
        wkr.progress.connect(lambda m: self.statusBar().showMessage(m))
        wkr.finished.connect(lambda a, b: (self._busy(False), self._rebuild_tree(), self._on_select(),
                                                   self.statusBar().showMessage(f"字幕任务完成：处理 {a} 项")))

    def do_delete(self):
        sel = self._selected_items()
        if not sel: QMessageBox.information(self, "删除", "请先选择要删除的媒体"); return
        names = "\n".join(f"• {Path(i.path).name}" for i in sel[:10]) + (f"\n… 共 {len(sel)} 个" if len(sel) > 10 else "")
        if QMessageBox.question(self, "确认删除", f"将以下媒体移入应用回收站（可恢复）：\n\n{names}\n\n视频及其字幕/NFO 伴随文件一并移走。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes: return
        dest = TRASH_DIR / datetime.now().strftime("%Y%m%d-%H%M%S"); dest.mkdir(parents=True, exist_ok=True)
        moved = 0
        for it in sel:
            src = Path(it.path)
            if not src.is_file(): continue
            try:
                shutil.move(str(src), str(dest / src.name)); moved += 1
                for side in src.parent.iterdir():
                    if side.is_file() and side != src and side.name.startswith(src.stem) and side.suffix.lower() in {".srt",".ass",".ssa",".sub",".idx",".vtt",".nfo",".sup",".pgs",".jpg",".png"}:
                        try: shutil.move(str(side), str(dest / side.name))
                        except Exception: pass
                if src.parent.is_dir() and not any(src.parent.iterdir()):
                    try: src.parent.rmdir()
                    except OSError: pass
            except Exception as e: QMessageBox.warning(self, "删除失败", f"{src}\n{e}")
        self.items = [i for i in self.items if i not in sel]
        self._rebuild_tree(); self.statusBar().showMessage(f"已移入回收站 {moved} 个文件 → {dest}")

    def do_settings(self):
        dlg = SettingsDialog(self, self.settings)
        if dlg.exec():
            self.settings = dlg.settings; save_settings(self.settings)
            self.statusBar().showMessage("设置已保存")

def main():
    app = QApplication(sys.argv)
    w = MainWindow(); w.show()
    # 启动后自动扫描一次（可缓存命中则秒开）
    w.do_scan()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
