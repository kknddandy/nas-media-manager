"""SQLite 缓存：按路径 + size + mtime 增量复用 ffprobe 结果，元数据单独缓存。"""
from __future__ import annotations
import json, os, sqlite3, threading
from pathlib import Path
from .scanner import MediaItem

DEFAULT_DB = Path(os.environ.get("NAS_MEDIA_DB", "~/.cache/nas-media-manager/library.db")).expanduser()

class LibraryDB:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = Path(path).expanduser(); self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)  # 扫描/补全在 QThread 中用
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.conn.execute("""CREATE TABLE IF NOT EXISTS items (
            path TEXT PRIMARY KEY, size INTEGER, mtime REAL, data TEXT, enriched_at TEXT)""")
        self.conn.commit()

    def get(self, path: str, size: int, mtime: float) -> MediaItem | None:
        with self._lock:
            row = self.conn.execute("SELECT data, mtime, size FROM items WHERE path=?", (path,)).fetchone()
        if row and row["size"] == size and abs(row["mtime"] - mtime) < 1:
            try: return MediaItem(**json.loads(row["data"]))
            except Exception: return None
        return None

    def put(self, item: MediaItem):
        try: mtime = os.stat(item.path).st_mtime
        except OSError: mtime = 0
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO items(path,size,mtime,data) VALUES(?,?,?,?)",
                              (item.path, item.size, mtime, json.dumps(item.to_dict(), ensure_ascii=False)))
            self.conn.commit()

    def put_enriched(self, item: MediaItem):
        self.put(item)
        with self._lock:
            self.conn.execute("UPDATE items SET enriched_at=? WHERE path=?", ("now", item.path))
            self.conn.commit()

    def remove(self, path: str):
        with self._lock:
            self.conn.execute("DELETE FROM items WHERE path=?", (path,))
            self.conn.commit()

    def enriched_paths(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self.conn.execute("SELECT path FROM items WHERE enriched_at IS NOT NULL")}
