# NAS 媒体管理器（Kodi 媒体库桌面客户端）

管理 `/mnt/NAS/Movies` 与 `/mnt/NAS/TV Shows`：树状媒体库、画质/音质/大小/字幕详情、海报缩略图、字幕下载、删除。

## 功能

- **树状显示**：电影按系列分组（≥2 部同系列自动归组）；剧集按「剧 > 季 > 集」层级。
- **详情：中英文名、年份、IMDb 评分（本地 Kodi `.nfo` → TMDB/OMDb 补全；免 Key 时取 Rotten Tomatoes Tomatometer）、视频编码/分辨率/帧率/HDR、音频编码/声道/语言、文件大小、加入时间（文件 mtime）、外部/内嵌字幕、海报。
- **扫描缓存**：`ffprobe` 结果存入 SQLite（`~/.cache/nas-media-manager/library.db`），按 size+mtime 增量复用。
- **字幕下载**：zimuku.org（移植 Kodi 插件的云锁验证码 OCR + cookie 复用）+ assrt.net 官方 API 双源，优先级 **中英双语 > 中文 > 英文**；同语言档内按制作信息签名评分（来源 REMUX/BluRay/WEB-DL、分辨率、编码、音轨/HDR、版本、制作组），并多查询（标题/年份、原文件名、中文名、标题+来源+分辨率）。保存到视频所在目录（`.zh.srt` / `.en.srt` / `.简体&英文.srt`，支持 zip/rar/tar 解包选优）。正则查询全空时用 8099 本地 AI 换词重试（设置可关）。
- **同步验证**：下载后自动检查时间轴结构（条数、首末位置、密度、语言），并用 ffmpeg `silencedetect` 测语音区间做重叠率与 ±90s 偏移搜索；偏移可信时自动校准时间轴，验证失败则删档换下一个候选（设置可关）。
- **删除**：确认后连同字幕/NFO 伴随文件移入 `~/.local/share/nas-media-manager/trash/`（可恢复），不再有内容时清理空目录。
- **海报**：本地 `poster.jpg`/`folder.jpg` 等优先，其次 TMDB 下载缓存。

## 运行

```bash
./scripts/run.sh
```

首次运行自动创建 `.venv`（Python 3.12）并安装 PySide6。需要图形环境（X11/Wayland）。

## 配置

启动后点 ⚙ 设置，或编辑 `~/.config/nas-media-manager/settings.json`：

| 字段 | 说明 |
|---|---|
| `movies_root` / `tv_root` | 媒体根目录，默认 `/mnt/NAS/Movies`、`/mnt/NAS/TV Shows` |
| `tmdb_api_key` | TMDB API Key（补全中英文名/评分/海报，可选） |
| `omdb_api_key` | OMDb API Key（真实 IMDb 评分，可选） |
| `assrt_token` | assrt.net Token（注册后在用户面板查看；不填则仅用 zimuku.org） |

未配置任何 API Key 时，仍可免配置获取烂番茄（Rotten Tomatoes）Tomatometer 评分；TMDB/OMDb Key 仅用于中文名、海报与真实 IMDb 分。字幕下载的 zimuku.org 无需 Key，assrt 需要 Token。

## 测试

```bash
uv run --python .venv/bin/python pytest tests/ -q
```

## 结构

```
src/nas_media_manager/
  scanner.py    文件名解析 / ffprobe / .nfo / 字幕与海报发现
  db.py         SQLite 增量缓存
  metadata.py   RT（免 Key）+ TMDB/OMDb 补全
  rottentomatoes.py  Rotten Tomatoes 搜索页评分抓取
  subtitles.py  编排 + 优先级排序
  zimuku.py     zimuku.org（Yunsuo OCR + cookie 复用 + HTML 解析）
  assrt.py      assrt.net 官方 API
  archive.py    zip/rar/tar 解包选优
  app.py        PySide6 界面（树 + 详情，后台线程扫描/补全/字幕）
```
