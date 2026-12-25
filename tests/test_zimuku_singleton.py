import sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager import zimuku as zm
from nas_media_manager.scanner import MediaItem
from nas_media_manager.subtitles import SubtitleDownloader


def test_shared_client_singleton_and_config_refresh():
    c1 = zm.get_shared_client(ai_port=8099, ai_model="m1")
    c2 = zm.get_shared_client(ai_port=9999, ai_model="m2")
    assert c1 is c2
    assert c2.ai_port == 9999 and c2.ai_model == "m2"  # 后续调用刷新 AI 配置，不重建
    assert c2.log is zm._dispatch_log


def test_log_sinks_dispatch_and_unregister():
    seen1, seen2 = [], []
    zm.register_log(seen1.append); zm.register_log(seen2.append)
    try:
        zm._dispatch_log("hello")
        assert seen1 == ["hello"] and seen2 == ["hello"]
    finally:
        zm.unregister_log(seen1.append); zm.unregister_log(seen2.append)
    # bound method 每次访问是新对象，但相等性按 __self__+__func__，set 可去重/注销
    class Sink:
        def __init__(self): self.msgs = []
        def __call__(self, m): self.msgs.append(m)
    s = Sink(); zm.register_log(s); zm.register_log(s)  # 重复注册只保留一个
    zm._dispatch_log("once"); assert s.msgs == ["once"]
    zm.unregister_log(s); zm._dispatch_log("gone"); assert s.msgs == ["once"]


def test_downloader_uses_shared_client_and_close_unregisters():
    dl = SubtitleDownloader(log=lambda m: None)
    assert dl.zimuku is zm.get_shared_client()
    assert dl.log in zm._LOG_SINKS
    dl.close()
    assert dl.log not in zm._LOG_SINKS


def test_concurrent_search_keeps_own_item():
    """共享单例并发搜索两集时，各自解析必须用自己的 item（旧 _last_item 会串台）。"""
    c = zm.ZimukuClient.__new__(zm.ZimukuClient)
    c.base = "https://zimuku.org"; c.log = lambda m: None
    c.ai_fallback = False; c._inited = True
    html = ('<table><tr><td><a href="/sub/1">Show S01E01 中文字幕</a></td></tr>'
            '<tr><td><a href="/sub/2">Show S01E02 中文字幕</a></td></tr></table>').encode()
    def fake_get(url, **kw):
        time.sleep(0.15)  # 强制两线程交错
        return {}, html
    c._get = fake_get
    it1 = MediaItem(path="/x/Show.S01E01.mkv", kind="episode", title_en="Show", season=1, episode=1)
    it2 = MediaItem(path="/x/Show.S01E02.mkv", kind="episode", title_en="Show", season=1, episode=2)
    results = {}
    def run(k, it):
        results[k] = c.search(it)
    t1 = threading.Thread(target=run, args=("e1", it1)); t2 = threading.Thread(target=run, args=("e2", it2))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert [c_["id"] for c_ in results["e1"]] == ["https://zimuku.org/sub/1"], results
    assert [c_["id"] for c_ in results["e2"]] == ["https://zimuku.org/sub/2"], results
