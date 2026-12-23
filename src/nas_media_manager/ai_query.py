"""正则查询全空时的 AI 兜底：让 8099 本地模型从文件名/元数据提出替代查询词。

只在确定性查询（标题/年份/原文件名/中文名/制作信息）全部落空时调用；
任何异常、超时、非 JSON 输出都返回 []，绝不阻塞主流程。模型只提词，
最终候选仍走 zimuku 搜索页解析 + 匹配评分 + 同步验证。
"""
from __future__ import annotations
import json, os, re
from pathlib import Path
import requests
from .scanner import MediaItem

def suggest_queries(item: MediaItem, base_url: str = "http://127.0.0.1:8099",
                    model: str = "muse-glimmer-1.5-30b", timeout: int = 60, log=print) -> list[str]:
    prompt = (
        "You generate subtitle search keywords for a subtitle site (zimuku.org). "
        "Given the media filename and metadata below, propose up to 4 alternative search "
        "queries (different from the obvious title) that would find the right subtitle. "
        "Prefer: the show's other/Chinese title, the numeric show id, the exact release "
        "name, title+season. Reply with ONLY a JSON array of strings, no explanation.\n\n"
        f"filename: {Path(item.path).name}\n"
        f"kind: {item.kind}\n"
        f"title_en: {item.title_en or ''}\n"
        f"title_cn: {item.title_cn or ''}\n"
        f"show_name: {item.show_name or ''}\n"
        f"year: {item.year or ''}  season: {item.season or ''}  episode: {item.episode or ''}\n"
        f"resolution: {item.resolution or ''}  codec: {item.video_codec or ''}"
    )
    try:
        r = requests.post(f"{base_url}/v1/chat/completions",
                          json={"model": model, "temperature": 0.3,
                                "messages": [{"role": "user", "content": prompt}]},
                          timeout=timeout)
        if not r.ok: return []
        content = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\[.*?\]", content, re.S)
        if not m: return []
        vals = json.loads(m.group(0))
        out = []
        for v in vals:
            if isinstance(v, str) and v.strip() and v.strip() not in out:
                out.append(v.strip())
        if out: log(f"AI 兜底查询词: {out}")
        return out[:4]
    except Exception as e:
        log(f"AI 兜底失败（忽略）: {e}"); return []
