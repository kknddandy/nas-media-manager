# NAS 媒体库管理器

面向 Kodi 的桌面媒体库客户端（PySide6），管理 `/mnt/NAS/Movies` 与 `/mnt/NAS/TV Shows`：
树状媒体库、中英文名与评分、画质/音质标签、海报缩略图、字幕下载、删除、消息中心。

## 功能

- **树状显示**：电影按系列分组（≥2 部同系列自动归组）；剧集按「剧 > 季 > 集」层级。
  表头可点击排序（名称 / 英文名 / 标签 / 大小 / 评分 / 加入时间），默认按加入时间降序。
- **详情**：中文名 + 英文名、年份、评分、标签（4K / x265 / 10bit / HDR10 / 7.1 TrueHD Atmos / 双语…）、
  文件大小、加入时间（文件 mtime）、外部/内嵌字幕、简介、海报。列表行与详情海报均有占位图兜底，行高统一。
- **扫描缓存**：`ffprobe` 结果存入 SQLite（`~/.cache/nas-media-manager/library.db`），按 size + mtime 增量复用；
  4 线程并行探测。纯数字文件名（如 `1.mp4`）扫描时按目录名重建为标准名（电影取文件夹名，
  剧集取文件夹名 + SxxExx），伴随字幕/NFO 同步改名。
- **元数据补全（免 Key 优先）**：扫描后自动补全从未尝试过的条目——烂番茄（Rotten Tomatoes）
  Tomatometer 评分 + 500×750 海报（CDN 缩略图改尺寸下载并缓存）、中文名（英文标题在
  zimuku 搜字幕，从候选标题投票提取）；有 TMDB/OMDb Key 时再补中文名、类型、真实 IMDb 分。
- **字幕下载**：zimuku.org（移植 Kodi 插件的云锁验证码 OCR + cookie 复用）+ assrt.net 官方 API 双源，
  优先级 **中英双语 > 中文 > 英文**；同语言档内先按字幕质量分（zimuku 星级 / assrt vote_score，0–10 分）、
  再按制作信息签名匹配（来源 REMUX/BluRay/WEB-DL、分辨率、编码、音轨/HDR、版本、制作组）。
  保存到视频所在目录（`.简体&英文.srt` 等，支持 zip/rar/tar 解包选优，落盘即解压后的 `.srt`/`.ass`，Kodi 可直接识别）。
  正则查询全空时用本地 AI 换词重试（端口可在设置里改，默认 8099）。
  「🎬 补全所有字幕」串行处理全部缺偏好语言字幕的条目（与单独下载同一流程，zimuku 不再并发；
  后台任务之间仍可并行）；启动前检查字幕源可用性。语言偏好（中文 / 英文 / 中英双语，可多选，
  默认中文 + 双语）在设置里配置。zimuku 连接失败后自动熔断（60s 起指数退避），期间直接改用其他源。
- **同步验证**：下载后用 ffmpeg `silencedetect` 测语音区间做重叠率与 ±90s 偏移搜索；
  偏移可信时自动校准时间轴，验证失败则删档换下一个高分候选。
- **并行后台任务**：扫描 / 补全 / 字幕按类型互斥、可并行；关窗时自动取消并等待落盘，
  已补全条目写入 `enriched_at` 标记，下次不再重复自动补。
- **删除**：确认后连同字幕/NFO 伴随文件移入 `~/.local/share/nas-media-manager/trash/`（可恢复）。
- **消息中心**：底部面板实时显示后台任务日志（时间戳 + 成功绿/失败红着色），可自动滚动、清空。

## 运行

```bash
./scripts/run.sh
```

首次运行自动创建 `.venv` 并安装 PySide6。需要图形环境（X11/Wayland）。

## 配置

启动后点 ⚙ 设置，或编辑 `~/.config/nas-media-manager/settings.json`：

| 字段 | 说明 |
|---|---|
| `movies_root` / `tv_root` | 媒体根目录，默认 `/mnt/NAS/Movies`、`/mnt/NAS/TV Shows` |
| `tmdb_api_key` | TMDB API Key（中文名/类型/海报，可选） |
| `omdb_api_key` | OMDb API Key（真实 IMDb 评分，可选） |
| `assrt_token` | assrt.net Token（注册后在用户面板查看；不填则仅用 zimuku.org） |
| `ai_port` | 本地 AI 端口（字幕正则搜不到时用本地模型换词，默认 8099） |
| `ai_model` | 本地 AI 模型名（默认 `muse-glimmer-1.5-30b`） |
| `verify_subtitles` / `auto_shift` | 下载后验证同步 / 偏移可信时自动校准 |
| `ai_fallback` | 正则搜不到时用本地 AI 换词 |
| `auto_posters` | 扫描后自动下载缺失海报/评分/中文名 |

未配置任何 API Key 时，仍可免配置获取烂番茄评分、海报与中文名；TMDB/OMDb Key 仅用于中文名、类型与真实 IMDb 分。

## 测试

```bash
PYTHONPATH=src .venv/bin/python -m pytest tests/ -q
```

## 结构

```
src/nas_media_manager/
  app.py            PySide6 界面（树 + 详情 + 消息中心，后台线程扫描/补全/字幕）
  scanner.py        文件名解析 / ffprobe / .nfo / 字幕与海报发现 / 数字文件名重建
  db.py             SQLite 增量缓存
  metadata.py       RT（免 Key）+ zimuku 中文名 + TMDB/OMDb 补全
  rottentomatoes.py 烂番茄搜索页评分与海报抓取
  subtitles.py      字幕编排 + 优先级排序
  zimuku.py         zimuku.org（Yunsuo OCR + cookie 复用 + HTML 解析）
  assrt.py          assrt.net 官方 API
  ai_query.py       正则搜不到时用本地 AI 换词
  match.py          制作信息签名与匹配评分
  verify.py         同步验证（silencedetect 重叠率 + 偏移搜索 + 校准）
  archive.py        zip/rar/tar 解包选优
tests/              单测（核心解析 / 字幕源 / 匹配验证 / 标签海报 / 数字重命名）
```
