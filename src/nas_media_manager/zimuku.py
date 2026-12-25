"""zimuku.org 字幕源（移植自 Kodi 插件 pizzamx/zimuku_for_kodi，GPL）。

流程：
- 云锁 Yunsuo 防火墙：挑战页内嵌 base64 BMP 五位数字验证码 → 纯 Python 模板 OCR
  （100×27、每字 20px、9 个采样点）→ 置 srcurl cookie，提交到根路径
  /?security_verify_data=…&security_verify_img=<hex(验证码)>，拿到
  security_session_verify cookie 后存盘复用，后续免验证码。
- 搜索：/search?q=<标题>（剧集追加 .Sxx）；首页面直接命中用 tr 行，
  否则进入 div.item.prel 季页面取 div.subs tbody。
- 语言：首页面取 img alt（「简体中文字幕 English字幕 双语字幕」），季页面取 td.tac.lang img title。
- 下载：详情页 li.dlsub → 下载列表页 div.clearfix 的链接 → 按 Content-Disposition
  取文件名，>1KB 才接受；zip/rar/tar 交给 archive.extract_best 挑最优成员。
"""
from __future__ import annotations
import base64, http.cookiejar, os, re, struct, threading, time, urllib.parse
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from .archive import extract_best, SUB_EXTS
from .scanner import MediaItem

# ---- 纯 stdlib BMP OCR（移植自 Kodi 插件 ocr.py） ----
class BmpOcr:
    IMG_WIDTH, IMG_HEIGHT, CHAR_WIDTH, NUM_CHARS = 100, 27, 20, 5
    PIXEL_DATA_OFFSET = 54
    SAMPLE_POINTS = [(10, 7), (7, 8), (12, 8), (10, 13), (7, 19), (12, 19), (10, 20), (6, 13), (14, 13)]
    DIGIT_TEMPLATES = {
        '0': [1, 1, 1, 1, 1, 1, 1, 1, 0], '1': [0, 1, 0, 0, 0, 0, 1, 0, 0],
        '2': [1, 0, 1, 0, 1, 0, 1, 0, 0], '3': [1, 0, 1, 1, 0, 1, 1, 0, 0],
        '4': [0, 0, 1, 0, 0, 1, 0, 0, 0], '5': [1, 1, 0, 0, 0, 1, 1, 0, 0],
        '6': [1, 0, 1, 1, 1, 1, 1, 1, 0], '7': [1, 0, 1, 0, 0, 0, 0, 0, 0],
        '8': [1, 1, 1, 1, 1, 1, 1, 0, 0], '9': [1, 1, 1, 0, 1, 0, 1, 0, 0],
    }
    def __init__(self, b64_string: str):
        self.image_data = base64.b64decode(b64_string)
        if len(self.image_data) < self.PIXEL_DATA_OFFSET or self.image_data[:2] != b'BM':
            raise ValueError("not a BMP")
        width = struct.unpack_from('<i', self.image_data, 18)[0]
        height = struct.unpack_from('<i', self.image_data, 22)[0]
        if (width, height) != (self.IMG_WIDTH, self.IMG_HEIGHT):
            raise ValueError(f"expected 100x27, got {width}x{height}")
        self.row_stride = (self.IMG_WIDTH * 3 + 3) & ~3
    def _pixel(self, x, y):
        offset = self.PIXEL_DATA_OFFSET + ((self.IMG_HEIGHT - 1 - y) * self.row_stride) + (x * 3)
        return self.image_data[offset:offset + 3]  # BGR
    def _is_fg(self, x, y):
        b, g, r = self._pixel(x, y)
        return (r + g + b) / 3 < 70
    def recognize(self) -> str:
        out, offset = [], 0
        for i in range(self.NUM_CHARS):
            vec = [1 if self._is_fg(i * self.CHAR_WIDTH + px - offset, py) else 0 for px, py in self.SAMPLE_POINTS]
            best, best_diff = '?', float('inf')
            for digit, tpl in self.DIGIT_TEMPLATES.items():
                diff = sum(a != b for a, b in zip(vec, tpl))
                if diff < best_diff: best, best_diff = digit, diff
            if best == '1': offset += 1
            elif best == '4': offset -= 1
            out.append(best)
        return "".join(out)

def _to_hex(s: str) -> str: return "".join("%02x" % ord(c) for c in s)

CN_NUM = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二', '十三', '十四', '十五']

_COOKIE_LOCK = threading.Lock()
_INIT_LOCK = threading.Lock()
_REQUEST_LOCK = threading.Lock()  # 全局：同时只允许一条 zimuku 请求链（搜索/下载/验证码），避免多线程并发打爆站点
# 熔断：一次逻辑请求（含重试）失败即认为 zimuku 不可达，暂停一段冷却时间（60s 起指数退避，封顶 600s）直接跳过，
# 避免 1292 项批量任务里每项都等 30s 超时
_BREAKER_LOCK = threading.Lock()
_BREAKER = {"down_until": 0.0, "fails": 0, "cooldown": 60.0}
_BREAKER_THRESHOLD = 1
_BREAKER_COOLDOWN_MAX = 600.0

def _breaker_open() -> bool:
    with _BREAKER_LOCK:
        return time.monotonic() < _BREAKER["down_until"]

class ZimukuClient:
    def __init__(self, base_url: str = "https://zimuku.org", cookie_file: str | Path | None = None, log=print,
                 ai_fallback: bool = True, ai_port: int = 8099, ai_model: str = "muse-glimmer-1.5-30b"):
        self.base = base_url.rstrip("/")
        self.log = log
        self.ai_fallback = ai_fallback
        self.ai_port = ai_port
        self.ai_model = ai_model
        self.cookie_file = Path(cookie_file).expanduser() if cookie_file else None
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "Mozilla/5.0 (compatible; MSIE 10.0; Windows NT 6.1; Trident/6.0)",
                               "Accept": "text/html, application/xhtml+xml, */*",
                               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                               "Accept-Encoding": "gzip, deflate", "Connection": "Keep-Alive"})
        self.verify_max_try = 3
        self._inited = False
        self._breaker_logged = False
        self._load_cookies()

    # ---- cookie 持久化 ----
    def _load_cookies(self):
        if not self.cookie_file or not self.cookie_file.exists(): return
        try:
            jar = http.cookiejar.MozillaCookieJar(str(self.cookie_file)); jar.load(ignore_discard=True, ignore_expires=True)
            self.s.cookies.update(jar)
        except Exception as e: self.log(f"zimuku: 载入 cookie 失败: {e}")
    def _save_cookies(self):
        if not self.cookie_file: return
        try:
            self.cookie_file.parent.mkdir(parents=True, exist_ok=True)
            jar = http.cookiejar.MozillaCookieJar(str(self.cookie_file))
            for c in self.s.cookies: jar.set_cookie(c)
            # 原子写：先写临时文件再替换，避免补全/字幕并行时互相覆盖
            with _COOKIE_LOCK:
                tmp = self.cookie_file.with_suffix(".tmp")
                jar.save(filename=str(tmp), ignore_discard=True, ignore_expires=True)
                os.replace(tmp, self.cookie_file)
        except Exception as e: self.log(f"zimuku: 保存 cookie 失败: {e}")

    def _init_site(self):
        # 共享单例时多个 worker 并发首次握手只做一次；_get 内部再取 _REQUEST_LOCK
        with _INIT_LOCK:
            if self._inited: return
            init = f"{self.base}/?security_verify_data=313932302c31303830"
            for _ in range(2):
                _, body = self._get(init)
                if body is not None and not self._is_challenge(body): break
            self._inited = True

    @staticmethod
    def _is_challenge(content: bytes | None) -> bool:
        return bool(content) and b'class="verifyimg"' in content

    def _get(self, url: str, **kwargs) -> tuple[dict, bytes | None]:
        if _breaker_open():
            return {}, None  # 熔断中：立即跳过，不再等 30s 超时
        with _REQUEST_LOCK:
            if _breaker_open(): return {}, None
            last_exc = None
            for attempt in range(2):  # 连接超时退避重试一次
                try:
                    r = self.s.get(url, timeout=(10, 30), **kwargs)
                    if self._is_challenge(r.content) and self._verify(url, r):
                        r = self.s.get(url, timeout=(10, 30), **kwargs)
                    with _BREAKER_LOCK:
                        _BREAKER["fails"] = 0; _BREAKER["down_until"] = 0.0; _BREAKER["cooldown"] = 60.0
                    return r.headers, r.content
                except Exception as e:
                    last_exc = e
                    if attempt == 0:
                        time.sleep(2); continue
            with _BREAKER_LOCK:
                _BREAKER["fails"] += 1
                if _BREAKER["fails"] >= _BREAKER_THRESHOLD:
                    cd = _BREAKER["cooldown"]
                    _BREAKER["down_until"] = time.monotonic() + cd
                    _BREAKER["cooldown"] = min(cd * 2, _BREAKER_COOLDOWN_MAX)
            if not self._breaker_logged:
                self._breaker_logged = True
                self.log(f"zimuku: 连接失败（{type(last_exc).__name__}），暂停使用 zimuku 一段时间（60s 起指数退避），自动改用其他源")
            self.log(f"zimuku: 请求失败 {url}: {last_exc}")
            return {}, None

    def _verify(self, url: str, first: requests.Response | None = None) -> bool:
        for attempt in range(self.verify_max_try):
            try:
                resp = first if (attempt == 0 and first is not None) else self.s.get(url, timeout=30)
                if not self._is_challenge(resp.content):
                    self._save_cookies(); return True
                soup = BeautifulSoup(resp.content, "html.parser")
                img = soup.find(attrs={"class": "verifyimg"})
                src = img.get("src", "") if img else ""
                marker = "data:image/bmp;base64,"
                if marker not in src: self.log("zimuku: 挑战页无验证码图"); return False
                try: code = BmpOcr(src.split(marker)[1]).recognize()
                except Exception as e: self.log(f"zimuku: OCR 失败: {e}"); first = None; continue
                self.log(f"zimuku: 验证码 OCR={code}")
                if not code.isdigit() or len(code) != 5: first = None; continue
                host = urllib.parse.urlsplit(url).hostname
                self.s.cookies.set("srcurl", _to_hex(url), path="/", domain=host)
                m = re.search(rb"security_verify_data=([0-9a-fA-F]+)", resp.content or b"")
                verify_data = m.group(1).decode() if m else "313932302c31303830"
                parsed = urllib.parse.urlsplit(url)
                verify_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/",
                    f"security_verify_data={verify_data}&security_verify_img={_to_hex(code)}", ""))
                self.s.get(verify_url, timeout=30, headers={"Referer": url})
                confirmed = self.s.get(url, timeout=30)
                if not self._is_challenge(confirmed.content):
                    self._save_cookies(); return True
                self.log("zimuku: 验证码被拒，重试"); first = None
            except Exception as e:
                self.log(f"zimuku: 验证异常: {e}"); first = None
        return False

    # ---- 解析（纯函数，便于测试） ----
    def _langs_from_row(self, tr, mode: int) -> list[str]:
        langs: list[str] = []
        try:
            if mode == 1:
                alt = (tr.img.get("alt") or "").replace("\xa0", " ")
                langs = [p.rstrip("字幕").strip() for p in alt.split() if p.strip()]
            else:
                td = tr.find("td", class_="tac lang")
                langs = [(x.get("title") or "").rstrip("字幕").strip() for x in td.find_all("img")] if td else []
        except Exception: pass
        return langs

    def _row_rating(self, tr) -> float:
        """字幕质量分 0–10：优先取 title="字幕质量:X分"，否则由 allstarXX（0–50）换算。"""
        el = tr.find("i", class_="rating-star")
        if el:
            m = re.search(r"字幕质量[:：]\s*(\d+(?:\.\d+)?)\s*分", el.get("title", ""))
            if m: return float(m.group(1))
            m = re.search(r"allstar(\d+)", " ".join(el.get("class", [])))
            if m: return int(m.group(1)) / 5.0
        return 0.0

    def _row_to_candidate(self, tr, mode: int) -> dict | None:
        if tr.a is None: return None
        if "还有" in tr.a.text or "/subs/" in tr.a.get("href", ""): return None  # 「还有 N 个字幕」聚合行，非字幕条目
        if re.search(r"(?:\.sup(?![A-Za-z])|(?<![A-Za-z])SUP(?![A-Za-z]))", tr.a.text, re.I) and not re.search(r"\.(srt|ass|ssa|zip|rar|7z|tar)(?![A-Za-z])", tr.a.text, re.I):
            return None  # 纯 SUP（PGS 图文）无法文本验证，跳过
        langs = self._langs_from_row(tr, mode)
        if any("双语" in l for l in langs): lang = "dual"
        elif any("简体" in l or "简" in l for l in langs): lang = "chi"
        elif any("繁" in l for l in langs): lang = "cht"
        elif any("English" in l or "英" in l for l in langs): lang = "eng"
        else: lang = "chi"
        return {"provider": "zimuku", "id": urllib.parse.urljoin(self.base, tr.a["href"]),
                "lang": lang, "title": tr.a.text.strip(), "release_name": tr.a.text.strip(),
                "langs": langs, "rating": self._row_rating(tr)}

    def parse_first_page(self, html: bytes, item: MediaItem) -> list[dict]:
        soup = BeautifulSoup(html or b"", "html.parser")
        rows = [tr for tr in soup.find_all("tr") if tr.a is not None]
        if item.kind != "episode":  # 电影：返回全部
            return [c for r in rows if (c := self._row_to_candidate(r, 1))]
        s_e, s_e_cn = f"S{item.season:02d}E{item.episode:02d}", f"第{item.season}季第{item.episode}集"
        hits = []
        for tr in reversed(rows):
            if s_e in tr.a.text.upper() or s_e_cn in tr.a.text:
                c = self._row_to_candidate(tr, 1)
                if c: hits.append(c)
        return hits

    def parse_season_page(self, html: bytes, item: MediaItem) -> list[dict]:
        soup = BeautifulSoup(html or b"", "html.parser")
        box = soup.find("div", class_="subs box clearfix")
        if not box or box.tbody is None: return []
        s_e, s_e_cn = f"S{item.season:02d}E{item.episode:02d}", f"第{item.season}季第{item.episode}集"
        hits, all_c = [], []
        for tr in reversed([t for t in box.tbody.find_all("tr") if t.a is not None]):
            c = self._row_to_candidate(tr, 2)
            if not c: continue
            all_c.append(c)
            if s_e in tr.a.text.upper() or s_e_cn in tr.a.text: hits.append(c)
        return hits or all_c

    def _search_query(self, query: str, item: MediaItem) -> list[dict]:
        _, data = self._get(f"{self.base}/search?q={urllib.parse.quote(query)}")
        return self.parse_first_page(data, item) if data else []  # item 显式传入，避免共享单例 _last_item 竞态

    def _queries(self, item: MediaItem, sig) -> list[str]:
        title = (item.show_name or item.title_en or "") if item.kind == "episode" else (item.title_en or item.show_name or "")
        stem = Path(item.path).stem
        if item.kind == "episode":
            qs = []
            if item.season: qs.append(f"{title}.S{item.season:02d}")
            qs.append(stem)
            if item.title_cn: qs.append(item.title_cn)
            # 文件名 SxxExx 前缀清洗：去掉中文前缀与「中英字幕」等标记，留 11.22.63 这类标识
            prefix = re.split(r"[Ss]\d{1,2}[Ee]\d{1,3}", stem, maxsplit=1)[0]
            cleaned = re.sub(r"[\u4e00-\u9fff]+", " ", prefix)
            cleaned = re.sub(r"\b(中英字幕|中字|双语|字幕)\b", " ", cleaned)
            cleaned = re.sub(r"[^A-Za-z0-9. ]", " ", cleaned).strip()
            if cleaned and cleaned not in qs: qs.append(cleaned)
            return qs
        qs = []
        if item.year: qs.append(f"{title} {item.year}")
        qs.append(stem)
        extras = " ".join(sorted(sig.resolutions | sig.sources | sig.codecs))
        if extras: qs.append(f"{title} {item.year or ''} {extras}".strip())
        return qs

    def search(self, item: MediaItem) -> list[dict]:
        from .match import extract_signature
        if _breaker_open(): return []
        self._init_site()
        sig = extract_signature(item)
        queries = self._queries(item, sig)
        seen, out = set(), []
        for q in queries:
            for cand in self._search_query(q, item):
                if cand["id"] in seen: continue
                seen.add(cand["id"]); out.append(cand)
            # 剧集首查询已命中精确集时不必再翻季页面（_search_query 已按 SxxExx 过滤）
            if item.kind == "episode" and out and any(
                f"S{item.season:02d}E{item.episode:02d}" in c["title"].upper() or f"第{item.season}季第{item.episode}集" in c["title"]
                for c in out if item.season and item.episode):
                break
        if out: return out
        if self.ai_fallback:  # 正则查询全空 → 本地 AI 换词重试（电影与剧集共用）
            from .ai_query import suggest_queries
            for q in suggest_queries(item, base_url=f"http://127.0.0.1:{self.ai_port}", model=self.ai_model, log=self.log):
                if q not in queries:
                    hits = self._search_query(q, item)
                    if hits: return hits
        if item.kind != "episode": return []
        # 未命中：逐个查询结果页找季条目，翻季页面找精确集
        for q in queries:
            _, data = self._get(f"{self.base}/search?q={urllib.parse.quote(q)}")
            if not data: continue
            soup = BeautifulSoup(data, "html.parser")
            for s in soup.find_all("div", class_="item prel clearfix")[:3]:
                link = s.find("div", class_="title")
                if not link or not link.a: continue
                _, page = self._get(urllib.parse.urljoin(self.base, link.a["href"]))
                if page:
                    hits = self.parse_season_page(page, item)
                    if hits: return hits
        return []

    # ---- 下载 ----
    def download(self, cand: dict, dest: Path) -> Path:
        self._init_site()
        _, data = self._get(cand["id"])
        soup = BeautifulSoup(data or b"", "html.parser")
        dl = soup.find("li", class_="dlsub")
        if not dl or not dl.a: raise ValueError("详情页无下载链接")
        list_url = urllib.parse.urljoin(cand["id"], dl.a["href"])
        _, list_data = self._get(list_url)
        soup = BeautifulSoup(list_data or b"", "html.parser")
        box = soup.find("div", {"class": "clearfix"})
        if not box: raise ValueError("下载列表页无链接")
        last_err = None
        for a in box.find_all("a"):
            url = urllib.parse.urljoin(list_url, a.get("href", ""))
            try:
                headers, payload = self._get(url, headers={"Referer": list_url})
                cd = headers.get("Content-Disposition", "")
                if "filename=" not in cd: continue
                filename = cd.split("filename=")[1].strip().strip('"').strip("'")
                if payload and len(payload) > 1024:
                    if Path(filename).suffix.lower() in SUB_EXTS:
                        dest.with_suffix(Path(filename).suffix.lower()).write_bytes(payload)
                        return dest.with_suffix(Path(filename).suffix.lower())
                    got = extract_best(payload, filename)
                    if got:
                        out = dest.with_suffix(got[1]); out.write_bytes(got[0]); return out
                else:
                    last_err = f"{filename} 仅 {len(payload or b'')} 字节"
            except Exception as e: last_err = str(e)
        raise ValueError(f"所有下载链接失败: {last_err}")

# ---- 进程级共享单例 ----
# 补全（中文名投票）与字幕下载共用一个 Session/cookie/验证码状态，避免重复握手；
# 所有请求仍由 _REQUEST_LOCK 串行化。日志经 sink 注册表分发：worker 构造时注册
# progress.emit，结束时注销，无 sink 时回退 print。
_SHARED_LOCK = threading.Lock()
_SHARED_CLIENT: ZimukuClient | None = None
_LOG_SINKS_LOCK = threading.Lock()
_LOG_SINKS: set = set()

def register_log(log) -> None:
    if log is not None:
        with _LOG_SINKS_LOCK: _LOG_SINKS.add(log)

def unregister_log(log) -> None:
    with _LOG_SINKS_LOCK: _LOG_SINKS.discard(log)

def _dispatch_log(msg: str) -> None:
    with _LOG_SINKS_LOCK: sinks = list(_LOG_SINKS)
    if not sinks:
        print(msg); return
    for s in sinks:
        try: s(msg)
        except Exception: pass

def get_shared_client(cookie_file=None, ai_fallback: bool = True, ai_port: int = 8099,
                      ai_model: str = "muse-glimmer-1.5-30b") -> ZimukuClient:
    global _SHARED_CLIENT
    with _SHARED_LOCK:
        if _SHARED_CLIENT is None:
            _SHARED_CLIENT = ZimukuClient(cookie_file=cookie_file, log=_dispatch_log,
                                          ai_fallback=ai_fallback, ai_port=ai_port, ai_model=ai_model)
        else:  # 后续调用刷新 AI 配置，cookie/session 不重建
            _SHARED_CLIENT.ai_fallback = ai_fallback
            _SHARED_CLIENT.ai_port = ai_port
            _SHARED_CLIENT.ai_model = ai_model
        return _SHARED_CLIENT
