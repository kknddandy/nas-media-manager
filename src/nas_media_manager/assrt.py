"""assrt.net（射手网/伪）字幕源 — 官方 REST API https://2.assrt.net/api/doc。

流程：GET https://api.assrt.net/v1/sub/search?token=…&q=<文件名去扩展名>&cnt=15&no_muxer=1
→ 对前若干条调 /v1/sub/detail?id=… 取 url / filelist（filelist 优先直链 .srt/.ass）→ 下载。
语言：lang.desc 含「双语」判双语；langlist 含 langchi/langcht 判中/繁，langeng 判英文。
Token 在 assrt.net 注册后于用户面板查看（https://2.assrt.net/usercp.php），20 次/分钟/IP。
"""
from __future__ import annotations
import os, threading, time
from pathlib import Path
import requests
from .archive import extract_best, SUB_EXTS
from .scanner import MediaItem

API = "https://api.assrt.net/v1"

def _norm_vote(vote_score) -> float:
    """assrt vote_score 归一化到 0–10（文档示例见 0 与 50，量纲不确定，按区间换算）。"""
    try: v = float(vote_score)
    except Exception: return 0.0
    if v <= 10: return v
    if v <= 50: return v / 5.0
    return min(10.0, v / 10.0)

def lang_from_assrt(sub: dict) -> str:
    lang = sub.get("lang") or {}
    desc = str(lang.get("desc") or "")
    keys = set((lang.get("langlist") or {}).keys())
    if "双语" in desc: return "dual"
    if "langcht" in keys: return "cht"
    if "langchi" in keys: return "chi"
    if "langeng" in keys: return "eng"
    if "双" in desc: return "dual"
    return "chi"  # assrt 以中文为主，缺失时按中文处理

class AssrtClient:
    def __init__(self, token: str = "", log=print):
        self.token = token or os.environ.get("ASSRT_TOKEN", "")
        self.log = log
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "NASMediaManager/0.1"})
        self._rate_lock = threading.Lock(); self._last_api = 0.0

    @property
    def configured(self) -> bool: return bool(self.token)

    def _api(self, endpoint: str, **params) -> dict:
        if not self.token: return {}
        with self._rate_lock:  # assrt 限 20 次/分钟/IP：API 调用间至少间隔 3.1s
            wait = 3.1 - (time.monotonic() - self._last_api)
            if wait > 0: time.sleep(wait)
            self._last_api = time.monotonic()
        try:
            r = self.s.get(f"{API}/{endpoint}", params={"token": self.token, **params}, timeout=20)
            d = r.json() if r.ok else {}
            return d if d.get("status") == 0 else {}
        except Exception as e:
            self.log(f"assrt: {endpoint} 失败: {e}"); return {}

    def search(self, item: MediaItem) -> list[dict]:
        stem = Path(item.path).stem
        # 1) 忽略制作组/参数（no_muxer） 2) 精确发布名（含制作组） 3) 标题兜底
        queries = [(stem, {"no_muxer": 1}), (stem, {}),
                   (item.title_en or item.show_name or "", {})]
        seen, subs = set(), []
        for idx, (q, extra) in enumerate(queries):
            if not q: continue
            d = self._api("sub/search", q=q, cnt=15, **extra)
            for sub in (d.get("sub") or {}).get("subs") or []:
                if sub.get("id") not in seen:
                    seen.add(sub.get("id")); subs.append(sub)
            if idx == 1 and subs: break  # 两个发布名查询都跑过即可，不必再按标题搜
        out = []
        for sub in subs[:8]:
            det = self._api("sub/detail", id=sub.get("id"))
            det_subs = (det.get("sub") or {}).get("subs") or []
            if not det_subs: continue
            ds = det_subs[0]
            out.append({"provider": "assrt", "id": ds.get("id"), "lang": lang_from_assrt(ds),
                        "title": ds.get("title") or ds.get("native_name") or "",
                        "release_name": ds.get("videoname") or "", "url": ds.get("url") or "",
                        "filelist": ds.get("filelist") or [], "filename": ds.get("filename") or "",
                        "rating": _norm_vote(ds.get("vote_score"))})
        return out

    def download(self, cand: dict, dest: Path) -> Path:
        # filelist 直链优先（单文件 .srt/.ass，避免整包）
        for f in cand.get("filelist") or []:
            name = f.get("f") or ""
            if name.lower().endswith(SUB_EXTS) and f.get("url"):
                try:
                    r = self.s.get(f["url"], timeout=30)
                    if r.ok and len(r.content) > 1024:
                        out = dest.with_suffix(Path(name).suffix.lower()); out.write_bytes(r.content); return out
                except Exception: pass
        if not cand.get("url"): raise ValueError("assrt 候选无下载地址")
        r = self.s.get(cand["url"], timeout=30); r.raise_for_status()
        filename = cand.get("filename") or ""
        if filename.lower().endswith(SUB_EXTS):
            dest.write_bytes(r.content); return dest
        got = extract_best(r.content, filename)
        if got:
            out = dest.with_suffix(got[1]); out.write_bytes(got[0]); return out
        raise ValueError("assrt 下载内容无法解包为字幕")
