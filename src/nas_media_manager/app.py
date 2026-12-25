"""NAS 媒体管理器 — 桌面客户端（PySide6）。

树状库：电影（系列分组）/ 剧集（剧 > 季 > 集）；右侧详情 + 海报。
操作：扫描（ffprobe + SQLite 缓存）、TMDB 元数据补全、字幕下载（双语>中文>英文）、删除（移入应用回收站）。
"""
from __future__ import annotations
import html as _html, json, os, shutil, sys, traceback
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import QRect, QThread, Qt, Signal, QSize, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTreeWidget, QTreeWidgetItem, QLabel, QPushButton, QLineEdit, QDialog, QFormLayout,
    QMessageBox, QSplitter, QScrollArea, QFrame, QProgressBar, QStatusBar, QToolBar,
    QSizePolicy, QDialogButtonBox, QAbstractItemView, QDockWidget, QPlainTextEdit, QCheckBox)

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
                    "verify_subtitles": True, "auto_shift": True, "ai_fallback": True,
                    "auto_posters": True, "ai_port": 8099, "ai_model": "muse-glimmer-1.5-30b", "subtitle_languages": ["zh", "dual"]}

def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try: s.update(json.loads((CONFIG_DIR / "settings.json").read_text()))
    except Exception: pass
    return s

def save_settings(s: dict):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_DIR / "settings.json.tmp"
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2))
    os.chmod(tmp, 0o600)  # 含 API Key/Token，仅本人可读
    os.replace(tmp, CONFIG_DIR / "settings.json")

def fmt_size(n: int) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024: return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"

def fmt_duration(sec: float | None) -> str:
    if not sec: return "—"
    h, rem = divmod(int(sec), 3600); m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"

def is_sidecar(src: Path, side: Path) -> bool:
    """同 stem 或 stem+点号前缀的伴随文件；避免 S01E01 误 matched S01E010。"""
    return side.stem == src.stem or side.name.startswith(src.stem + ".")

_PLACEHOLDER_CACHE: dict[tuple, QPixmap] = {}

def _placeholder_pixmap(title: str, year: int | None, w: int, h: int) -> QPixmap:
    """无海报时的占位图：按标题哈希着色的渐变 + 首字大字 + 片名/年份，尺寸恒定。"""
    key = (title, year, w, h)
    if key in _PLACEHOLDER_CACHE: return _PLACEHOLDER_CACHE[key]
    pix = QPixmap(w, h); pix.fill(QColor("#141a24"))
    p = QPainter(pix)
    import zlib
    hue = (zlib.crc32(title.encode("utf-8")) % 360) / 360.0
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, QColor.fromHsvF(hue, 0.45, 0.32))
    grad.setColorAt(1.0, QColor.fromHsvF((hue + 0.08) % 1.0, 0.55, 0.14))
    p.fillRect(pix.rect(), QBrush(grad))
    # 胶片齿孔边框
    p.setBrush(QColor(0, 0, 0, 90)); p.setPen(Qt.PenStyle.NoPen)
    for yy in range(4, h - 4, 10): p.drawRect(2, yy, 3, 5); p.drawRect(w - 5, yy, 3, 5)
    # 首字
    first = title.strip()[:1] or "?"
    f = QFont("", int(h * 0.34), QFont.Weight.Bold); p.setFont(f)
    p.setPen(QColor(255, 255, 255, 150))
    p.drawText(pix.rect().adjusted(8, 6, -8, -8), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter, first)
    # 片名（小字，底部，带暗色衬底防贴边裁切）
    if w >= 120:
        strip_h = max(28, int(h * 0.12))
        p.fillRect(0, h - strip_h, w, strip_h, QColor(0, 0, 0, 110))
        text = (title + (f"  ({year})" if year else ""))[:28]
        size = max(11, int(h * 0.045))
        while size > 8:
            fnt = QFont("", size); p.setFont(fnt)
            if __import__("PySide6.QtGui").QtGui.QFontMetrics(fnt).horizontalAdvance(text) <= w - 20: break
            size -= 1
        p.setPen(QColor(255, 255, 255, 225))
        p.drawText(QRect(10, h - strip_h, w - 20, strip_h),
                   Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter, text)
    p.end()
    _PLACEHOLDER_CACHE[key] = pix
    return pix

_POSTER_PIX_CACHE: dict[tuple, QPixmap] = {}

def poster_pixmap(path: str, w: int, h: int) -> QPixmap | None:
    """带缓存的海报缩略图：避免每次重建树/切换选中都从磁盘解码大图。"""
    if not path or not Path(path).is_file(): return None
    key = (path, w, h, Path(path).stat().st_mtime)
    pix = _POSTER_PIX_CACHE.get(key)
    if pix is None:
        src = QPixmap(path)
        if src.isNull(): return None
        pix = src.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if len(_POSTER_PIX_CACHE) > 600: _POSTER_PIX_CACHE.clear()
        _POSTER_PIX_CACHE[key] = pix
    return pix

def poster_icon(path: str, title: str = "", year: int | None = None, w=48, h=68):
    pix = poster_pixmap(path, w, h)
    if pix is not None: return QIcon(pix)
    return QIcon(_placeholder_pixmap(title or "?", year, w, h))

def build_tags(it: MediaItem) -> list[str]:
    """音视频标签，如 ['4K', 'x265', '10bit', 'HDR10', '7.1 TrueHD Atmos']。"""
    tags: list[str] = []
    def add(t): 
        if t and t not in tags: tags.append(t)
    # 分辨率：按宽度判级（2.39:1 宽银幕 1920×804 / 3840×1608 属 1080p / 4K 级），高度兜底
    try:
        w, h = (int(x) for x in (it.resolution or "").split("×"))
        add("4K" if w >= 3840 or h >= 2160 else "1080p" if w >= 1920 or h >= 1080 else "720p" if w >= 1280 or h >= 720 else f"{h}p")
    except Exception:
        import re as _re
        m = _re.search(r"\b(2160p|1080p|720p|480p|4k|uhd)\b", it.path, _re.I)
        if m: add("4K" if m.group(1).lower() in ("2160p", "4k", "uhd") else m.group(1).lower())
    # 编码 / 位深
    add({"hevc": "x265", "h264": "x264", "av1": "AV1", "vp9": "VP9", "mpeg2video": "MPEG-2"}.get((it.video_codec or "").lower(), ""))
    if "10le" in (it.pix_fmt or "") or "10be" in (it.pix_fmt or "") or "10bit" in it.path.lower(): add("10bit")
    # HDR
    hdr = it.hdr or ""
    if "Dolby Vision" in hdr: add("DV")
    elif "HDR10+" in hdr: add("HDR10+")
    elif "HDR10" in hdr: add("HDR10")
    elif hdr: add("HDR")
    # 音轨：声道 + 编码，如「5.1 DTS」「7.1 TrueHD Atmos」
    import re as _re
    has_atmos = bool(_re.search(r"\batmos\b", it.path, _re.I))
    for a in it.audio[:2]:
        raw = a.get("channels") or a.get("layout") or ""  # channels 已归一化（Stereo/5.1…），layout 是 ffprobe 原始小写
        layout = {"stereo": "Stereo", "mono": "Mono"}.get(raw.lower(), raw)
        code = {"dts": "DTS", "truehd": "TrueHD", "eac3": "E-AC3", "ec3": "E-AC3", "ac3": "AC3",
                "aac": "AAC", "flac": "FLAC", "pcm_s16le": "PCM", "pcm_s24le": "PCM"}.get((a.get("codec") or "").lower(), "")
        tag = " ".join(x for x in (layout, code) if x)
        if has_atmos and code in ("TrueHD", "DTS") and "Atmos" not in tag: tag = (tag + " Atmos").strip()
        add(tag)
    # 字幕语言
    if any(s.get("dual") for s in it.external_subs): add("双语")
    elif any(s.get("lang") in ("zh", "chs", "cht", "chi", "cn") for s in it.external_subs): add("中字")
    if any(s.get("lang") in ("en", "eng") for s in it.external_subs): add("英字")
    return tags

# ---------- 后台任务 ----------
class ScanWorker(QThread):
    progress = Signal(int, str); finished = Signal(list)
    def __init__(self, settings, db): super().__init__(); self.settings, self.db = settings, db; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def run(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from nas_media_manager.scanner import plan_numeric_renames, apply_numeric_renames
        jobs, cached_items, n = [], [], 0
        for kind, root in (("movie", self.settings["movies_root"]), ("episode", self.settings["tv_root"])):
            rp = Path(root)
            if not rp.is_dir(): continue
            # 纯数字文件名（1.mp4 等）→ 按目录名重建，伴随字幕/NFO 同步改名
            try:
                plan = plan_numeric_renames(rp, kind)
                if plan:
                    moved = apply_numeric_renames(plan)
                    for old, _new, _sc in plan: self.db.remove(str(old))
                    if moved: self.progress.emit(0, f"已按目录名重建 {moved} 个数字命名文件")
            except Exception: traceback.print_exc()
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
                    jobs.append((str(p), kind, show, cn, str(rp)))
        items = list(cached_items)
        def _build(args):
            path, kind, show, cn, root = args
            if self.cancelled: return None
            it = build_item(path, kind, show, cn, search_root=root)
            if self.cancelled: return None  # 取消后不再写 DB，避免关窗后仍有线程落盘
            self.db.put(it); return it
        done = 0
        pool = ThreadPoolExecutor(max_workers=4)  # ffprobe 是子进程，4 线程并行探测
        try:
            for fut in as_completed([pool.submit(_build, j) for j in jobs]):
                if self.cancelled: break
                done += 1
                try:
                    it = fut.result()
                    if it is not None: items.append(it)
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
        en = MetadataEnricher(self.settings.get("tmdb_api_key", ""), self.settings.get("omdb_api_key", ""), log=self.progress.emit)
        done = 0
        try:
            for idx, it in enumerate(self.items, 1):
                if self.cancelled: break
                self.progress.emit(f"补全元数据 {idx}/{len(self.items)}: {Path(it.path).name[:50]}")
                try: en.enrich(it)
                except Exception: traceback.print_exc()
                try: self.db.put_enriched(it)  # 每条完成即落盘（含失败标记 enriched_at，下次不再自动重补）
                except Exception: traceback.print_exc()
                done += 1
        finally:
            en.close()  # 注销共享 zimuku 单例的日志 sink
        self.finished.emit(done)

class SubtitleWorker(QThread):
    progress = Signal(str); finished = Signal(int, int)
    def __init__(self, settings, items): super().__init__(); self.settings, self.items = settings, items; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def _ai_port(self):
        try: return int(self.settings.get("ai_port") or 8099)
        except (TypeError, ValueError): return 8099
    def run(self):
        from nas_media_manager.scanner import find_external_subs
        dl = SubtitleDownloader(self.settings.get("assrt_token", ""), log=self.progress.emit,
                                verify=bool(self.settings.get("verify_subtitles", True)),
                                auto_shift=bool(self.settings.get("auto_shift", True)),
                                ai_fallback=bool(self.settings.get("ai_fallback", True)),
                                ai_port=self._ai_port(),
                                ai_model=self.settings.get("ai_model") or "muse-glimmer-1.5-30b",
                                subtitle_languages=self.settings.get("subtitle_languages"))
        ok = 0
        try:
            for it in self.items:
                if self.cancelled: break
                self.progress.emit(f"字幕: {Path(it.path).name[:60]}")
                try:
                    res = dl.download_for(it)
                    self.progress.emit(f"  → {res}")
                    if os.path.exists(res):  # 已保存（解压后 .srt/.ass）→ 刷新字幕探测，列表立刻更新
                        try: it.external_subs = find_external_subs(Path(it.path))
                        except Exception: pass
                    ok += 1
                except Exception as e: self.progress.emit(f"  ✗ {e}")
        finally:
            dl.close()  # 注销共享 zimuku 单例的日志 sink
        self.finished.emit(len(self.items), ok)

class AllSubtitlesWorker(QThread):
    """补全所有字幕：串行处理，与单独下载完全同一流程（zimuku 不再并发）。
    后台任务之间的并行靠 _launch 按类型互斥保证（扫描/补全/字幕可同时跑），不靠线程池。"""
    progress = Signal(str); finished = Signal(int, int)
    def __init__(self, settings, items): super().__init__(); self.settings, self.items = settings, items; self.cancelled = False
    def request_cancel(self): self.cancelled = True
    def _make_dl(self, log):
        return SubtitleDownloader(self.settings.get("assrt_token", ""), log=log,
                                  verify=bool(self.settings.get("verify_subtitles", True)),
                                  auto_shift=bool(self.settings.get("auto_shift", True)),
                                  ai_fallback=bool(self.settings.get("ai_fallback", True)),
                                  ai_port=self._ai_port(self.settings),
                                  ai_model=self.settings.get("ai_model") or "muse-glimmer-1.5-30b",
                                  subtitle_languages=self.settings.get("subtitle_languages"))
    @staticmethod
    def _ai_port(settings):
        try: return int(settings.get("ai_port") or 8099)
        except (TypeError, ValueError): return 8099
    def run(self):
        from nas_media_manager.scanner import find_external_subs
        from nas_media_manager.zimuku import _breaker_open
        dl = self._make_dl(self.progress.emit)
        ok = 0; done = 0
        try:
            for it in self.items:
                if self.cancelled: break
                if _breaker_open() and not self.settings.get("assrt_token"):
                    # 源已熔断且无备源：不再逐项空跑，立即停止（done < 总数，汇总如实反映）
                    self.progress.emit("zimuku 不可达（已熔断 24 小时），停止剩余条目；配置 assrt token 后可继续")
                    break
                done += 1
                try:
                    res = dl.download_for(it)
                    if os.path.exists(res):  # 已保存（解压后 .srt/.ass）→ 刷新字幕探测
                        try: it.external_subs = find_external_subs(Path(it.path))
                        except Exception: pass
                    if res and os.path.exists(res): ok += 1
                    self.progress.emit(f"[{done}/{len(self.items)}] {Path(it.path).name[:50]} → {res}")
                except Exception as e:
                    self.progress.emit(f"[{done}/{len(self.items)}] {Path(it.path).name[:50]} → ✗ {e}")
        finally:
            dl.close()  # 注销共享 zimuku 单例的日志 sink
        self.finished.emit(done, ok)

# ---------- 设置对话框 ----------
class SettingsDialog(QDialog):
    FIELDS = [("movies_root", "电影目录"), ("tv_root", "剧集目录"), ("tmdb_api_key", "TMDB API Key（可选）"),
              ("omdb_api_key", "OMDb API Key（可选）"), ("assrt_token", "assrt Token（2.assrt.net 注册后在用户面板查看；不填则仅用 zimuku.org）"),
              ("ai_port", "本地 AI 端口（字幕正则搜不到时用本地模型换词，默认 8099）"), ("ai_model", "本地 AI 模型名（8099 上）")]
    BOOL_FIELDS = [("verify_subtitles", "下载后验证同步"), ("auto_shift", "偏移可信时自动校准"),
                   ("ai_fallback", "正则搜不到时用本地 AI 换词（端口见上方）"), ("auto_posters", "扫描后自动下载缺失海报（烂番茄，免 Key）")]
    LANG_FIELDS = [("zh", "中文"), ("en", "英文"), ("dual", "中英双语")]
    def __init__(self, parent, settings):
        super().__init__(parent); self.setWindowTitle("设置"); self.settings = dict(settings)
        form = QFormLayout(self); self.inputs = {}; self.checks = {}
        for key, label in self.FIELDS:
            e = QLineEdit(str(self.settings.get(key, "")))
            if "password" in key: e.setEchoMode(QLineEdit.EchoMode.Password)
            self.inputs[key] = e; form.addRow(label, e)
        for key, label in self.BOOL_FIELDS:
            cb = __import__("PySide6.QtWidgets").QtWidgets.QCheckBox(label)
            cb.setChecked(bool(self.settings.get(key, True)))
            self.checks[key] = cb; form.addRow("", cb)
        # 字幕语言偏好：中文 / 英文 / 中英双语（可多选，默认中文+双语）
        saved_langs = set(self.settings.get("subtitle_languages") or ["zh", "dual"])
        self.lang_checks = {}
        lang_row = __import__("PySide6.QtWidgets").QtWidgets.QHBoxLayout()
        for key, label in self.LANG_FIELDS:
            cb = __import__("PySide6.QtWidgets").QtWidgets.QCheckBox(label)
            cb.setChecked(key in saved_langs)
            self.lang_checks[key] = cb; lang_row.addWidget(cb)
        lang_row.addStretch()
        form.addRow("字幕语言", lang_row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept); btns.rejected.connect(self.reject)
        form.addRow(btns)
    def accept(self):
        for k, e in self.inputs.items(): self.settings[k] = e.text().strip()
        for k, cb in self.checks.items(): self.settings[k] = cb.isChecked()
        self.settings["subtitle_languages"] = [k for k, cb in self.lang_checks.items() if cb.isChecked()]
        super().accept()

# ---------- 主窗口 ----------
class FlowLayout(__import__("PySide6.QtWidgets").QtWidgets.QLayout):
    """简单流式布局：标签不够宽时自动换行。"""
    def __init__(self, parent=None, spacing=8):
        super().__init__(parent); self._items = []; self._spacing = spacing
        if parent: self.setContentsMargins(0, 8, 0, 8)
    def addItem(self, item): self._items.append(item)
    def count(self): return len(self._items)
    def itemAt(self, index): return self._items[index] if 0 <= index < len(self._items) else None
    def takeAt(self, index):
        it = self._items.pop(index) if 0 <= index < len(self._items) else None
        return it
    def expandingDirections(self): return __import__("PySide6.QtCore").QtCore.Qt.Orientations(0)
    def hasHeightForWidth(self): return True
    def heightForWidth(self, w): return self._do_layout(QRect(0, 0, w, 0), True)
    def setGeometry(self, rect): super().setGeometry(rect); self._do_layout(rect, False)
    def sizeHint(self): return QSize(self._do_layout(QRect(0, 0, 400, 0), True), 30)
    def minimumSize(self): return QSize(0, 0)
    def _do_layout(self, rect, test_only):
        x, y, line_h = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            # 先判断是否换行，再设几何：原来是先摆再换行，导致每行最后一项越界
            if x > rect.x() and x + hint.width() > rect.right() + 1:
                x = rect.x(); y += line_h + self._spacing; line_h = 0
            if not test_only: item.setGeometry(QRect(x, y, hint.width(), hint.height()))
            x += hint.width() + self._spacing
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()

class MainWindow(QMainWindow):
    COLUMNS = ["名称", "英文名", "标签", "大小", "评分", "加入时间"]
    def __init__(self):
        super().__init__(); self.setWindowTitle("NAS 媒体库 — Kodi 管理"); self.resize(1800, 1000)
        self.settings = load_settings(); self.db = LibraryDB(); self.items: list[MediaItem] = []
        self._workers: list[QThread] = []  # 在途后台任务：禁止销毁运行中的 QThread
        self._active_kinds: set[str] = set()  # 按类型互斥：不同类型任务可并行，同一类型不重复
        self._build_ui(); self._apply_style()
        self.statusBar().showMessage("就绪 — 点击「扫描」开始（首次会用 ffprobe 探测全部文件，结果存入缓存）")

    def _build_ui(self):
        toolbar = QToolBar("主工具栏"); self.addToolBar(toolbar)
        for label, slot in [("🔄 扫描 / 刷新", self.do_scan), ("⭐ 补全元数据", self.do_enrich),
                            ("💬 下载字幕", self.do_subtitles), ("🎬 补全所有字幕", self.do_all_subtitles),
                            ("🗑 删除", self.do_delete), ("⚙ 设置", self.do_settings)]:
            b = toolbar.addAction(label); b.triggered.connect(slot)
        self.search = QLineEdit(); self.search.setPlaceholderText("搜索标题 / 文件名 / 路径…")
        self._search_timer = QTimer(self); self._search_timer.setSingleShot(True); self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._rebuild_tree)
        self.search.textChanged.connect(self._search_timer.start); toolbar.addWidget(self.search)  # 搜索防抖，避免每次击键全量重建树
        self.progress = QProgressBar(); self.progress.setVisible(False); toolbar.addWidget(self.progress)

        split = QSplitter(Qt.Orientation.Horizontal); self.setCentralWidget(split)
        self.tree = QTreeWidget(); self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.header().setSectionResizeMode(0, __import__("PySide6.QtWidgets").QtWidgets.QHeaderView.Stretch)
        for col, width in ((1, 260), (2, 240), (3, 380), (4, 100), (5, 100), (6, 145)):
            self.tree.header().setSectionResizeMode(col, __import__("PySide6.QtWidgets").QtWidgets.QHeaderView.Fixed)
            self.tree.setColumnWidth(col, width)
        self.tree.setIconSize(QSize(48, 68))
        self.tree.setUniformRowHeights(True)  # 所有行强制等高，不再因图标缺失塌陷
        self.tree.header().setSortIndicatorShown(True)
        self._sort_col, self._sort_order = 5, "desc"  # 默认：加入时间降序
        self.tree.header().sectionClicked.connect(self._on_header_sort)
        self.tree.itemClicked.connect(self._on_select); self.tree.itemSelectionChanged.connect(self._on_select)
        self.tree.setAlternatingRowColors(True); split.addWidget(self.tree)
        self.detail = QWidget(); self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.addWidget(QLabel("← 选择左侧媒体查看详情"), alignment=Qt.AlignmentFlag.AlignCenter)
        scroll = QScrollArea(); scroll.setWidget(self.detail); scroll.setWidgetResizable(True)
        split.addWidget(scroll); split.setStretchFactor(0, 3); split.setStretchFactor(1, 2)
        split.setSizes([950, 550])
        self._build_log_dock()

    def _build_log_dock(self):
        """消息中心：底部面板，实时显示后台任务日志（带时间戳与状态色）。"""
        dock = QDockWidget("💬 消息中心", self)
        dock.setAllowedAreas(Qt.DockWidgetArea.BottomDockWidgetArea)
        panel = QWidget(); layout = QVBoxLayout(panel)
        bar = QHBoxLayout()
        self._log_autoscroll = QCheckBox("自动滚动"); self._log_autoscroll.setChecked(True)
        clear_btn = QPushButton("清空"); clear_btn.clicked.connect(lambda: self.log_view.clear())
        bar.addWidget(self._log_autoscroll); bar.addWidget(clear_btn); bar.addStretch()
        layout.addLayout(bar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True); self.log_view.setMaximumBlockCount(2000)
        self.log_view.setStyleSheet("QPlainTextEdit { font-family: 'DejaVu Sans Mono', monospace; font-size: 15px; background: #0b0e14; border: 1px solid #232c3f; border-radius: 8px; }")
        layout.addWidget(self.log_view)
        dock.setWidget(panel); dock.setMinimumHeight(180)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.log("程序启动", "info")

    def log(self, msg: str, level: str = "info"):
        """向消息中心追加一条带时间戳的日志（仅主线程调用，经信号转发）。"""
        if not hasattr(self, "log_view"): return
        from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
        colors = {"info": "#b9c2d4", "success": "#6fcf8a", "error": "#ff7a7a", "warn": "#e8a13a"}
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertBlock()
        fmt = QTextCharFormat(); fmt.setForeground(QColor(colors.get(level, "#b9c2d4")))
        cursor.setCharFormat(fmt)
        cursor.insertText(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        if self._log_autoscroll.isChecked():
            self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())

    def _apply_style(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #0e1118; color: #e8ebf2; font-family: 'Noto Sans CJK SC', sans-serif; font-size: 20px; }
            QToolBar { background: #161c29; border: none; border-bottom: 1px solid #232c3f; spacing: 10px; padding: 8px 12px; }
            QToolButton { background: #1e2637; color: #dfe5f0; border: 1px solid #2c3852; border-radius: 8px; padding: 7px 14px; font-weight: 500; }
            QToolButton:hover { background: #2a3650; border-color: #e8a13a; color: #ffffff; }
            QToolButton:pressed { background: #e8a13a; color: #14100a; }
            QTreeWidget { background: #121722; alternate-background-color: #141a28; border: 1px solid #232c3f; border-radius: 10px; padding: 4px; outline: none; }
            QTreeWidget::item { padding: 2px 6px; }
            QTreeWidget::item:selected { background: #e8a13a; color: #14100a; }
            QTreeWidget::item:selected:!active { background: #6b541f; color: #f5e9d0; }
            QTreeWidget::item:hover { background: #1d2637; }
            QTreeWidget::branch { background: transparent; }
            QScrollBar:vertical { background: #121722; width: 10px; border: none; margin: 0; }
            QScrollBar::handle:vertical { background: #2c3852; border-radius: 5px; min-height: 30px; }
            QScrollBar::handle:vertical:hover { background: #e8a13a; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: none; background: transparent; }
            QScrollBar:horizontal { background: #121722; height: 10px; border: none; }
            QScrollBar::handle:horizontal { background: #2c3852; border-radius: 5px; min-width: 30px; }
            QHeaderView::section { background: #1a2233; color: #93a2bd; border: none; border-bottom: 1px solid #232c3f; padding: 8px 10px; font-size: 17px; font-weight: 600; letter-spacing: 0.3px; }
            QLineEdit { background: #1a2233; border: 1px solid #2c3852; border-radius: 8px; padding: 7px 12px; min-width: 260px; }
            QLineEdit:focus { border-color: #e8a13a; }
            QStatusBar { background: #161c29; color: #93a2bd; border-top: 1px solid #232c3f; }
            QProgressBar { border: 1px solid #2c3852; border-radius: 4px; background: #1a2233; min-height: 8px; max-height: 8px; }
            QProgressBar::chunk { background: #e8a13a; }
            QLabel#posterTitle { font-size: 30px; font-weight: 700; color: #ffffff; }
            QLabel#meta { color: #93a2bd; font-size: 19px; }
            QLabel#infoKey { color: #7e8da8; font-size: 17px; }
            QLabel#infoValue { color: #e8ebf2; font-size: 19px; }
            QLabel#chip { background: #1e2637; border: 1px solid #33405e; border-radius: 14px; padding: 5px 14px; color: #e8ebf2; font-size: 17px; font-weight: 500; }
            QLabel#posterFrame { border: 1px solid #2c3852; border-radius: 10px; background: #121722; padding: 4px; }
            QLabel#overview { color: #b9c2d4; line-height: 150%; }
            QScrollArea { border: none; background: transparent; }
            QCheckBox { spacing: 8px; }
        """)

    # ---- 树构建 ----
    def _leaf(self, it: MediaItem) -> QTreeWidgetItem:
        row = QTreeWidgetItem([it.title_cn or it.title_en or "—",
            it.title_en or "—",
            " · ".join(build_tags(it)[:5]) or "—",
            fmt_size(it.size), f"★ {it.imdb_rating:.1f}" if it.imdb_rating else (f"RT {it.rt_score}%" if it.rt_score else "—"),
            it.added[:10] if it.added else "—"])
        row.setData(0, Qt.ItemDataRole.UserRole, it); row.setIcon(0, poster_icon(it.poster, it.display_title, it.year, 48, 68))
        return row

    def _group(self, parent, name, poster="", year=None):
        it = QTreeWidgetItem([name]); it.setIcon(0, poster_icon(poster, name, year, 48, 68))
        it.setFont(0, QFont("", 19, QFont.Weight.Bold))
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
        self._apply_sort()
        self.statusBar().showMessage(f"电影 {len(movies)} · 剧集 {len(tv)} · 共 {len(self.items)} 个媒体文件")

    def _on_header_sort(self, col: int):
        if col == self._sort_col:
            self._sort_order = "asc" if self._sort_order == "desc" else "desc"
        else:
            self._sort_col, self._sort_order = col, ("desc" if col == 5 else "asc")
        self.tree.header().setSortIndicator(self._sort_col, Qt.SortOrder.DescendingOrder if self._sort_order == "desc" else Qt.SortOrder.AscendingOrder)
        self._apply_sort()

    def _sort_key(self, node, col: int):
        v = node.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(v, MediaItem):
            return [v.title_cn or v.title_en or "", v.title_en or "", " · ".join(build_tags(v)),
                    float(v.size or 0), float(v.imdb_rating or v.rt_score or 0), v.added or ""][col]
        # 分组：按组内聚合值排
        leaves = []
        def walk(n):
            for i in range(n.childCount()):
                c = n.child(i)
                if isinstance(c.data(0, Qt.ItemDataRole.UserRole), MediaItem): leaves.append(c.data(0, Qt.ItemDataRole.UserRole))
                else: walk(c)
        walk(node)
        return [node.text(0), "", "", sum(float(x.size or 0) for x in leaves),
                max([float(x.imdb_rating or x.rt_score or 0) for x in leaves], default=0.0),
                max([x.added for x in leaves if x.added], default="")][col]

    def _apply_sort(self):
        def sort_node(node):
            for i in range(node.childCount()): sort_node(node.child(i))
            kids = [node.child(i) for i in range(node.childCount())]
            if not kids: return
            kids.sort(key=lambda c: self._sort_key(c, self._sort_col), reverse=(self._sort_order == "desc"))
            for c in kids: node.removeChild(c)
            for c in kids: node.addChild(c)
        for i in range(self.tree.topLevelItemCount()): sort_node(self.tree.topLevelItem(i))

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
    def _clear_layout(self, layout):
        """递归彻底清除布局：先清子布局，再删控件（只删 widget 会留下旧布局的幽灵文字）。"""
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())
                item.layout().deleteLater()
            # spacer 等直接丢弃

    def _on_select(self):
        sel = self.tree.selectedItems()
        if not sel: return
        v = sel[0].data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(v, MediaItem): return
        it = v
        self._clear_layout(self.detail_layout)
        self.detail_layout.setContentsMargins(20, 20, 20, 20)
        self.detail_layout.setSpacing(10)
        # 海报卡：有图用图，无图用占位图（尺寸恒定 240×360）
        pix = poster_pixmap(it.poster, 240, 360) if (it.poster and Path(it.poster).is_file()) else None
        if pix is None:
            pix = _placeholder_pixmap(it.display_title, it.year, 240, 360)
        frame = QLabel(); frame.setPixmap(pix); frame.setObjectName("posterFrame")
        frame.setAlignment(Qt.AlignmentFlag.AlignCenter); frame.setFixedSize(248, 368)
        self.detail_layout.addWidget(frame, alignment=Qt.AlignmentFlag.AlignCenter)
        t = QLabel(f"{it.title_cn or it.title_en or '—'}")
        if it.title_cn and it.title_en: t.setText(f"{it.title_cn} · {it.title_en}")
        t.setObjectName("posterTitle"); t.setWordWrap(True); self.detail_layout.addWidget(t)
        parts = [f"{'剧集' if it.kind=='episode' else '电影'}", str(it.year or "—")]
        if it.season and it.episode: parts.append(f"S{it.season:02d}E{it.episode:02d}")
        if it.imdb_rating: parts.append("★ " + format(it.imdb_rating, ".1f"))
        if it.rt_score: parts.append(f"RT {it.rt_score}%")
        if not it.imdb_rating and not it.rt_score: parts.append("评分未知")
        parts += [fmt_duration(it.duration_sec), fmt_size(it.size)]
        meta = QLabel(" · ".join(parts))
        meta.setObjectName("meta"); meta.setWordWrap(True); self.detail_layout.addWidget(meta)
        # 标签流：4K / x265 / 10bit / HDR10 / 7.1 TrueHD Atmos / 双语 …
        flow = FlowLayout()
        for tag in build_tags(it):
            chip = QLabel(tag); chip.setObjectName("chip"); flow.addWidget(chip)
        if flow.count(): self.detail_layout.addLayout(flow)
        grid = __import__("PySide6.QtWidgets").QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 8, 0, 0); grid.setHorizontalSpacing(16); grid.setVerticalSpacing(10)
        rows = [("文件", Path(it.path).name),
                ("路径", it.path),
                ("加入时间", it.added[:16].replace("T", " ") if it.added else "—"),
                ("字幕", (" / ".join(s["label"] for s in it.external_subs) or "无外部字幕")
                            + (f" · 内嵌 {', '.join(s.get('language','?') for s in it.embedded_subs)}" if it.embedded_subs else "")),
                ("类型", ", ".join(it.genres) or "—")]
        for row, (k, val) in enumerate(rows):
            key = QLabel(k); key.setObjectName("infoKey"); grid.addWidget(key, row, 0)
            val_lbl = QLabel(val or "—"); val_lbl.setObjectName("infoValue"); val_lbl.setWordWrap(True)
            grid.addWidget(val_lbl, row, 1)
        self.detail_layout.addLayout(grid)
        if it.overview or it.nfo_plot:
            sep = QLabel("简介"); sep.setObjectName("infoKey"); self.detail_layout.addWidget(sep)
            p = QLabel(it.overview or it.nfo_plot); p.setObjectName("overview"); p.setWordWrap(True)
            self.detail_layout.addWidget(p)
        self.detail_layout.addStretch()

    # ---- 操作 ----
    def _busy(self, on: bool, msg=""):
        self.progress.setVisible(on)
        if on: self.progress.setRange(0, 0)
        if msg: self.statusBar().showMessage(msg)

    def _launch(self, worker: QThread, kind: str) -> bool:
        """按类型互斥：同类任务已在跑时拒绝；不同类型（扫描/补全/字幕）可并行。"""
        if kind in self._active_kinds:
            self.statusBar().showMessage(f"「{kind}」任务正在运行，请等待完成"); return False
        self._active_kinds.add(kind)
        self._workers.append(worker)
        def _done(*_args, _w=worker, _k=kind):
            self._active_kinds.discard(_k)
            if _w in self._workers: self._workers.remove(_w)
            _w.deleteLater()
        worker.finished.connect(_done)
        worker.start(); return True

    def closeEvent(self, event):
        if self._workers:
            for w in list(self._workers):
                w.request_cancel()
            # 单条字幕/补全链最长约 60-90s（多次 zimuku 请求 + ffmpeg 验证），等 90s 让当前条目收尾落盘
            for w in list(self._workers):
                w.wait(90000)
            if any(w.isRunning() for w in self._workers):
                event.ignore()
                self.statusBar().showMessage("正在取消任务（已完成部分已保存），请稍后再关闭…")
                return
        super().closeEvent(event)

    def do_scan(self):
        wkr = ScanWorker(self.settings, self.db)
        if not self._launch(wkr, "扫描"): return
        self._busy(True, "正在扫描…"); self.log("开始扫描媒体库…", "info")
        self.worker = wkr
        def _scan_prog(n, p):
            self.statusBar().showMessage(f"已扫描 {n} 个文件… {Path(p).name[:50]}")
            if n == 0 or n % 50 == 0: self.log(f"扫描进度: {n} 个文件… {Path(p).name[:50]}", "info")
        wkr.progress.connect(_scan_prog)
        wkr.finished.connect(self._on_scanned)

    def _on_scanned(self, items):
        self.items = items; self._busy(bool(self._active_kinds)); self._rebuild_tree()
        self.log(f"扫描完成：{len(items)} 个媒体文件", "success")
        self.statusBar().showMessage(f"扫描完成：{len(items)} 个媒体文件")
        if self.settings.get("auto_posters", True):
            # 只自动补从未尝试过的条目（enriched_at 未设置）：已尝试但没拿到海报/中文名的不再重复跑
            done = self.db.enriched_paths()
            missing = [i for i in self.items if (not i.poster or not i.title_cn) and i.path not in done]
            if missing: self._start_enrich(missing, f"扫描完成，自动补全 {len(missing)} 个缺失海报/评分/中文名…")

    def _start_enrich(self, sel: list, msg: str):
        wkr = EnrichWorker(self.settings, self.db, sel)
        if not self._launch(wkr, "补全元数据"): return
        self._busy(True, msg); self.log(f"开始补全元数据：{len(sel)} 项", "info")
        def _enrich_prog(m):
            self.statusBar().showMessage(m); self.log(m, "info")
        wkr.progress.connect(_enrich_prog)
        def _enrich_done(n):
            self._busy(bool(self._active_kinds)); self._rebuild_tree(); self._on_select()
            self.log(f"元数据补全完成：{n} 项", "success")
            self.statusBar().showMessage(f"元数据补全完成：{n} 项")
        wkr.finished.connect(_enrich_done)

    def do_enrich(self):
        sel = self._selected_items() or [i for i in self.items if not i.poster or not i.title_cn]
        if not sel: QMessageBox.information(self, "补全元数据", "无可补全项"); return
        self._start_enrich(sel, "正在补全元数据…（免 Key：烂番茄评分 + 海报）")

    def do_subtitles(self):
        sel = self._selected_items()
        if not sel: QMessageBox.information(self, "下载字幕", "请先在树中选择媒体（可多选、含分组）"); return
        wkr = SubtitleWorker(self.settings, sel)
        if not self._launch(wkr, "下载字幕"): return
        self._busy(True, "正在下载字幕…"); self.log(f"开始下载字幕：{len(sel)} 项", "info")
        def _sub_prog(m):
            self.statusBar().showMessage(m)
            # 成功/失败着色：含「成功/已下载/✓」绿，含「失败/未找到/✗」红
            level = "success" if any(k in m for k in ("成功", "已下载", "✓", "已保存")) else ("error" if any(k in m for k in ("失败", "未找到", "✗", "找不到")) else "info")
            self.log(m, level)
        wkr.progress.connect(_sub_prog)
        def _sub_done(a, b):
            self._busy(bool(self._active_kinds)); self._rebuild_tree(); self._on_select()
            self.log(f"字幕任务完成：处理 {a} 项", "success")
            self.statusBar().showMessage(f"字幕任务完成：处理 {a} 项")
        wkr.finished.connect(_sub_done)

    def do_all_subtitles(self):
        """补全所有字幕：串行处理全部缺偏好语言字幕的条目（与单独下载同一流程）。"""
        from nas_media_manager.subtitles import needs_subtitle
        from nas_media_manager.zimuku import _breaker_open
        if not self.items:
            QMessageBox.information(self, "补全所有字幕", "请先扫描媒体库"); return
        if _breaker_open() and not self.settings.get("assrt_token"):
            QMessageBox.warning(self, "补全所有字幕",
                "zimuku 暂不可达，且未配置 assrt token。\n请在设置中填写 assrt token，或等待 zimuku 恢复后再试。")
            return
        prefs = self.settings.get("subtitle_languages") or ["zh", "dual"]
        todo = [i for i in self.items if needs_subtitle(i, prefs)]
        if not todo:
            self.log("全部条目已有符合偏好的字幕，无需补全", "info")
            QMessageBox.information(self, "补全所有字幕", "全部条目已有符合偏好的字幕"); return
        wkr = AllSubtitlesWorker(self.settings, todo)
        if not self._launch(wkr, "补全所有字幕"): return
        self._busy(True, f"正在补全所有字幕…（{len(todo)} 项，串行处理）")
        self.log(f"开始补全所有字幕：{len(todo)} 项（偏好：{'/'.join(prefs)}，串行处理）", "info")
        def _prog(m):
            self.statusBar().showMessage(m)
            level = "success" if any(k in m for k in ("✓", "成功", "已保存")) else ("error" if any(k in m for k in ("✗", "失败", "未找到")) else "info")
            self.log(m, level)
        wkr.progress.connect(_prog)
        def _done(a, ok):
            self._busy(bool(self._active_kinds)); self._rebuild_tree(); self._on_select()
            self.log(f"补全所有字幕完成：成功 {ok}/{a}", "success")
            self.statusBar().showMessage(f"补全所有字幕完成：成功 {ok}/{a}")
        wkr.finished.connect(_done)

    def do_delete(self):
        sel = self._selected_items()
        if not sel: QMessageBox.information(self, "删除", "请先选择要删除的媒体"); return
        names = "\n".join(f"• {Path(i.path).name}" for i in sel[:10]) + (f"\n… 共 {len(sel)} 个" if len(sel) > 10 else "")
        if QMessageBox.question(self, "确认删除", f"将以下媒体移入应用回收站（可恢复）：\n\n{names}\n\n视频及其字幕/NFO 伴随文件一并移走。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes: return
        dest = TRASH_DIR / datetime.now().strftime("%Y%m%d-%H%M%S"); dest.mkdir(parents=True, exist_ok=True)
        moved = 0
        for idx, it in enumerate(sel):
            src = Path(it.path)
            if not src.is_file(): continue
            try:
                target = dest / src.name
                if target.exists(): target = dest / f"{idx}-{src.name}"  # 同名文件不覆盖回收站已有内容
                shutil.move(str(src), str(target)); moved += 1
                for side in src.parent.iterdir():
                    if side.is_file() and side != src and is_sidecar(src, side) \
                            and side.suffix.lower() in {".srt",".ass",".ssa",".sub",".idx",".vtt",".nfo",".sup",".pgs",".jpg",".jpeg",".png",".webp"}:
                        try:
                            sdest = dest / side.name
                            if sdest.exists(): sdest = dest / f"{idx}-{side.name}"
                            shutil.move(str(side), str(sdest))
                        except Exception: pass
                if src.parent.is_dir() and not any(src.parent.iterdir()):
                    try: src.parent.rmdir()
                    except OSError: pass
                self.db.remove(str(src))  # 同时删 DB 缓存行
            except Exception as e: QMessageBox.warning(self, "删除失败", f"{src}\n{e}")
        self.items = [i for i in self.items if i not in sel]
        self._rebuild_tree()
        self.log(f"已移入回收站 {moved} 个文件 → {dest}", "warn")
        self.statusBar().showMessage(f"已移入回收站 {moved} 个文件 → {dest}")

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
