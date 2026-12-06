# Now Playing → Discord Rich Presence

把 [Now Playing](https://github.com/Widdit/now-playing-service) 的正在播放信息推送到 Discord 个人资料：
歌名、歌手、专辑封面、实时进度条，鼠标悬停封面还能看到滚动歌词。

支持 **网易云音乐 / QQ音乐 / 酷狗音乐 / 酷我音乐 / 汽水音乐 / 全民K歌** 六个国内平台，
会根据 Now Playing 当前检测的平台自动切换对应的 Discord Application。

> **声明**：本项目是第三方工具，仅通过 Now Playing 提供的本地 API（`http://localhost:9863`）
> 读取播放信息。项目与 Now Playing 作者无隶属关系，也未获官方背书；「Now Playing」名称与
> 图标归其作者所有，本项目仅作描述性说明。

## 特性

- **多平台**：按平台自动切换 Discord 应用，状态栏能正确显示「正在听 网易云音乐 / QQ音乐 / …」
- **进度条**：交给 Discord 自行渲染，无需高频刷新
- **暂停不消失**：暂停时保留当前歌曲卡片，进度条冻结（而不是掉回「正在听 XXX」）
- **切歌无空档**：一首歌结束到下一首开始之间保持上一首卡片，不闪现空状态
- **封面容错**：新歌封面尚未就绪时先出卡片，几秒内自动补齐；超过时限则回退为应用图标，不会挂着上一首的错误封面
- **换歌先撤图**：切歌瞬间立即撤下旧封面，确认新封面归属后才重新显示，
  宁可短暂显示应用图标也不挂上一首的图
- **内置歌词源**：不再依赖 Now Playing 的歌词接口，直接向网易云 / QQ 音乐 / LRCLIB 搜索取词，
  彻底规避上游切歌瞬间 id 错位导致的「曲对词不对」
- **SMTC 精确进度**：直接读取 Windows 系统媒体控件的时间轴，修正 Now Playing 计时器的漂移
  （实测偏差可达 12 秒以上），进度条与歌词行都按真实位置显示
- **字段级择优**：位置、时长、专辑、播放状态逐项取最优来源，缺哪项就用 Now Playing 补哪项，
  不死板也不失控
- **多源封面补全**：Now Playing 给出占位图（如 QQ 音乐）时，自动向网易云 / QQ / 酷我 / iTunes
  检索同一首歌的真实封面，并优先采用当前播放平台的来源
- **无控制台运行**：提供隐藏窗口启动器，并自动把日志写入文件

## 环境要求

- Windows 10 / 11
- Python 3.9+
- Now Playing 正在运行（默认 `http://localhost:9863`）
- Discord 桌面客户端已登录

```bash
pip install pypresence requests pycryptodome
```

> `pycryptodome` 仅用于网易云 EAPI 请求签名。缺少它时程序仍可运行，
> 但网易云源会失效并自动降级到 QQ 音乐 / LRCLIB。

### 可选：启用 SMTC 精确进度

```bash
pip install winrt-runtime winrt-Windows.Media.Control winrt-Windows.Media ^
            winrt-Windows.Foundation winrt-Windows.Storage.Streams ^
            winrt-Windows.Foundation.Collections
```

安装后程序会自动启用；未安装则完全回退到 Now Playing 的进度，行为与旧版一致。
`winrt-runtime` 4.2.1 已提供 Python 3.11–3.15 的轮子。

## 进度来源

Now Playing 的 `seekbarCurrentPosition` 是它自己维护的计时器推算值，拖动进度条或
暂停恢复后会漂移（本机实测与真实位置相差 12–13 秒），进而让 Discord 进度条和
按进度匹配的歌词都不准。

本工具可改为直接读取 Windows SMTC：

| 来源 | 说明 |
|---|---|
| SMTC（优先） | 播放器上报的系统时间轴；播放中按 `last_updated_time` 外推到当前时刻，暂停时冻结 |
| Now Playing（回退） | SMTC 未安装、未匹配到会话、或数据过期时使用 |

会话匹配采用「平台进程名 + 歌名相似度」双重校验，避免读到浏览器或残留会话
（例如网易云对应 `cloudmusic.exe`，校验不过就宁可不采信）。

SMTC 的附加收益：`PLAYING/PAUSED` 由播放器直接上报，比 Now Playing 的 `isPaused`
更可靠（后者在应用内音量为 0 时会乱跳）；专辑名也往往更准确。

### 字段级择优（不同播放器上报能力不同）

实测各播放器通过 SMTC 提供的数据差异很大，因此本工具按字段分别取值，
而不是“整个会话要么用要么不用”：

| 平台 | 位置 | 时长 | 专辑 | 播放状态 |
|---|---|---|---|---|
| 网易云 | 有 | 无 | 有 | 有 |
| QQ 音乐 | 有 | 有 | 有 | 有 |
| 酷狗 | **无**（不上报时间轴） | 无 | 无 | 有 |

取值规则：

| 字段 | 优先 | 回退 |
|---|---|---|
| 位置 | SMTC（播放中外推、暂停冻结） | Now Playing |
| 时长 | SMTC | Now Playing |
| 专辑 | SMTC | Now Playing |
| 播放状态 | SMTC | Now Playing + 位置走动推断 |

「不上报时间轴」会被单独识别：酷狗这类播放器位置恒为 0，若直接采信会让进度条
永远停在开头，因此判定为无时间轴并回退 Now Playing，但它的播放状态仍然采用。

日志中会打印实际采用值与偏差：

```
[进度] SMTC   236.02s | NP   223s | 偏差 +13.0s | cloudmusic.exe 暂停
```

### 多源封面补全

Now Playing 对部分平台拿不到封面（实测 QQ 音乐返回 `spotify_no_cover.jpg` 占位图，
且专辑名为空）。此时本工具会自行检索：

| 顺序 | 来源 | 说明 |
|---|---|---|
| 1 | 当前播放平台 | 优先使用同平台封面（网易云 / QQ / 酷我） |
| 2 | 其他平台 | 相关度明显更高时允许胜出（“竞争”择优） |
| 3 | iTunes | 中英文覆盖都不错，作末位补充 |

- 所有候选必须通过相似度阈值（85 分）才会采用，宁可只显示应用图标也不张冠李戴；
- 补全到的专辑名、时长会顺带纠正 Now Playing 的空值或错误值；
- 结果写入磁盘缓存，同一首歌不重复请求；
- 网络故障不写负面缓存，稍后自动重试；
- 若补全失败，卡片不下发大图，显示你在 Developer Portal 设置的应用图标。

> 注意：网易云等播放器不通过 SMTC 上报总时长（恒为 0），因此进度条终点优先用 SMTC、
> 其次用 Now Playing 的 `duration`。

### 为什么不会挂上一首的封面

Now Playing 在切歌瞬间只更新歌名和歌手，`id`、专辑、封面仍停留在上一首（上游 Bug）。
实测两例：

| 正在播放 | NP 的 id | NP 的专辑 | NP 的封面 |
|---|---|---|---|
| 达尔文 - 林俊杰 | 青玉恋的 id | 青玉恋 | 青玉恋的图 |
| 星月落 - 浮生梦tuzi | 精卫的 id | 丧失年轻，勿失年华 | 精卫的图 |

因此本工具用三条互相独立的线索识别：

1. **换歌判定用「歌名+歌手」，不用 id** —— id 不更新也不会漏判；
2. **id 未更新探针**：歌名变了但 id 没变，说明上游整条数据链都没更新，
   此时连专辑名都是上一首的，直接判为残留（否则会和"同专辑复用"混淆）；
3. **专辑冲突探针**：SMTC 与 Now Playing 都给出专辑名却互相矛盾时，
   NP 的封面多半属于它自己那份陈旧专辑，一律不采信。
   这一条在**刚启动、还没有上一首基线**时同样有效。

封面比较用的是归一化后的**图片身份**（剥离协议、CDN 主机名、`?param=` 参数），
所以网易云在 `p1/p2/p3.music.126.net` 之间轮换不会造成漏判。

判为残留后立即撤下图片（卡片暂时显示应用图标），交给多源补全去取一张
按当前歌名/歌手重新检索的封面；补全结果迟到也会自动补上，不会永久无图。

> 注意：只有「同专辑、id 已更新」的连续曲目才允许复用同一张封面；
> 专辑名未知时一律先撤图，宁可短暂无图也不挂错图。

## 歌词来源

默认 `LYRIC_SOURCE_MODE = "builtin"`，由本工具自行搜索取词：

| 顺序 | 数据源 | 说明 |
|---|---|---|
| 1 | 网易云音乐 | EAPI 免登录接口；周杰伦因版权原因自动改走 QQ |
| 2 | QQ 音乐 | 搜索结果 + 明文 LRC 歌词接口（无需解密 QRC） |
| 3 | LRCLIB | 开放接口，中文冷门歌曲覆盖有限，作为末位兜底 |

关键设计：**只把 Now Playing 提供的歌名/歌手当作搜索关键词，绝不使用它返回的歌曲 id**，
因为该 id 在切歌瞬间可能仍指向上一首歌。搜索结果必须通过相似度评分（标题 65% + 歌手 35%，阈值 85）
才会被采用；宁可不显示歌词，也不硬选一首错歌。

可选模式：

- `builtin`（默认）：只用内置三源
- `nowplaying`：沿用 Now Playing 的 `/api/lyric`（旧行为，可能受上游错位影响）
- `hybrid`：内置优先，三源都确认失败时才回退 `/api/lyric`

## Discord Application 配置

Discord 状态栏里「正在听 XXX」的 XXX 来自 Application 的**名称**，无法动态修改，
所以需要给每个平台各建一个 Application：

1. 打开 [Discord Developer Portal](https://discord.com/developers/applications)，点击 **New Application**；
2. 名称填你想显示的平台名（例如 `网易云音乐`、`QQ音乐`），可顺便在 **General Information** 上传图标；
3. 复制 **Application ID**，填入 `ncm_rpc.py` 顶部 `PLATFORM_CLIENT_IDS` 对应的位置：
   ```python
   PLATFORM_CLIENT_IDS = {
       "netease": "你的网易云应用ID",
       "qq":      "你的QQ音乐应用ID",
       "kugou":   "你的酷狗应用ID",
       "kuwo":    "你的酷我应用ID",
       "soda":    "你的汽水应用ID",
       "wesing":  "你的全民K歌应用ID",
   }
   DEFAULT_CLIENT_ID = "兜底应用ID"   # 未单独配置的平台会用它
   ```
4. 只配一个也可以：把 ID 填到 `DEFAULT_CLIENT_ID`，所有平台都会显示同一个名字。

## 使用

| 文件 | 作用 |
|---|---|
| `ncm_rpc.py` | 主程序 |
| `lyric_provider.py` | 内置歌词源（网易云 / QQ / LRCLIB），可独立复用 |
| `smtc_source.py` | SMTC 进度/状态/元数据读取器（可选依赖 winrt），可独立复用 |
| `cover_provider.py` | 多源专辑封面检索（网易云 / QQ / 酷我 / iTunes），可独立复用 |
| `start_ncm.vbs` | 静默启动（隐藏窗口，等待 20 秒让 Discord / Now Playing 就绪，带单实例保护） |
| `stop_ncm.cmd` | 停止正在运行的实例 |
| `view_log.cmd` | 实时查看今日日志 |
| `install_autostart.vbs` | 安装开机自启（写入当前用户启动文件夹，无需管理员） |
| `uninstall_autostart.vbs` | 取消开机自启 |
| `logs/` | 日志目录（仅无控制台运行时生成），按日期分文件 |
| `lyric_cache/` | 歌词磁盘缓存（自动创建，勿提交） |

调试时也可以直接 `python ncm_rpc.py`，此时输出到控制台、不写日志文件。

## 配置项

| 配置项 | 默认 | 说明 |
|---|---|---|
| `BASE_URL` | `http://localhost:9863` | Now Playing 服务地址 |
| `SHOW_LYRIC_ON_HOVER` | `True` | 悬停显示歌词；`False` 则显示专辑名 |
| `NO_LYRIC_HOVER_TEXT` | `"纯音乐，请欣赏"` | 确认无歌词时的悬停文案；留空 `""` 则显示专辑名（歌词加载中不受影响） |
| `LYRIC_SOURCE_MODE` | `"builtin"` | `builtin` / `nowplaying` / `hybrid` |
| `LYRIC_CACHE_DIR` | `"lyric_cache"` | 歌词磁盘缓存目录 |
| `LYRIC_DISK_CACHE` | `True` | 是否启用磁盘缓存 |
| `LYRIC_NEGATIVE_TTL` | `1800` | “确认无歌词”的缓存有效期（秒） |
| `LYRIC_REQUEST_TIMEOUT` | `(3, 8)` | 歌词请求（连接超时, 读取超时）秒 |
| `COVER_WAIT_TIMEOUT_SEC` | `10` | 封面等待上限（秒），超时回退为应用图标 |
| `FALLBACK_COVER_ASSET` | `""` | 可选：Art Assets 兜底大图名称，留空则只显示应用图标 |
| `GAP_MAX_HOLD_SEC` | `1800` | 切歌空档最多保留上一首卡片多久（秒），`0` = 永不超时 |
| `SWITCH_GRACE_SEC` | `3.0` | 状态检测防抖时间（秒） |
| `POSITION_SOURCE` | `"auto"` | `auto` 优先 SMTC、失败回退；`smtc` 只用 SMTC；`nowplaying` 关闭 SMTC |
| `SMTC_REFRESH_SEC` | `5.0` | 重新枚举 SMTC 会话的间隔（秒） |
| `SMTC_TITLE_MIN_SCORE` | `70` | SMTC 会话歌名校验阈值，防止读到别的播放器 |
| `SMTC_MAX_EXTRAPOLATE_SEC` | `5.0` | 位置外推上限（秒），超过认为 SMTC 已停止刷新 |
| `COVER_ENRICH_ENABLED` | `True` | 是否在 Now Playing 封面不可用时启用多源补全 |
| `COVER_SOURCE_MODE` | `"auto"` | `auto` 多源择优；`off` 只用 Now Playing 的封面 |
| `POS_FREEZE_LIMIT` | `3` | 连续多少次播放位置不变才判定为真实暂停 |
| `PLATFORM_REFRESH_SEC` | `30` | 轮询当前平台的间隔（秒） |
| `ENABLE_FILE_LOG` | `True` | 无控制台运行时是否写日志 |

## 已知限制

- 封面和歌曲信息由 Now Playing 提供，若上游在整首歌生命周期内都没取到封面，本工具只能回退为应用图标，无法凭空生成正确封面；
- Discord 对 Rich Presence 更新有频率限制（约每 20 秒 5 次），歌词悬停的刷新频率受此约束；
- 内置歌词源只处理标准 LRC；QQ 的逐字歌词（QRC）未解密移植，若某首歌只有逐字源则会降级到其他源；
- 相似度匹配不做繁简转换，云端结果以简体为主，偶有繁体歌词仍可正常显示但不参与匹配归一化；
- 外部歌词接口非官方接口，若平台调整可能失效；届时可切换 `LYRIC_SOURCE_MODE = "nowplaying"` 回退；
- SMTC 依赖播放器自身是否上报时间轴：网易云需借助 InfLink 等插件恢复 SMTC 输出；
  酷狗只上报播放状态、不上报时间轴，此时位置回退 Now Playing；
  浏览器类播放器的 SMTC 位置更新稀疏，会被判为过期而回退；
- SMTC 对网易云不提供总时长（恒为 0），此时时长取 Now Playing；
- 多源封面依赖各平台搜索接口，若接口调整可能失效；届时可设 `COVER_SOURCE_MODE = "off"` 关闭，
  卡片会显示应用图标。

## 致谢

- [Widdit/now-playing-service](https://github.com/Widdit/now-playing-service) — 提供歌曲信息与歌词 API
- [Widdit/now-playing-frontend](https://github.com/Widdit/now-playing-frontend) — Now Playing 前端
- [WXRIW/Lyricify-Lyrics-Helper](https://github.com/WXRIW/Lyricify-Lyrics-Helper) — 网易云 EAPI 签名算法原始实现（Apache-2.0）
- [LRCLIB](https://lrclib.net) — 开放歌词接口
- [pywinrt](https://github.com/pywinrt/pywinrt) — Windows Runtime 的 Python 绑定（SMTC 读取）
- [iTunes Search API](https://performance-partners.apple.com/search-api) — 封面检索补充来源
- [pypresence](https://github.com/qwertyquerty/pypresence) — Discord IPC 封装

## 许可证

本项目基于 [MIT License](LICENSE) 开源，可自由使用、修改与分发。
`lyric_provider.py` 中移植的网易云 EAPI 签名算法源自 WXRIW/Lyricify-Lyrics-Helper（Apache-2.0）
经 Widdit/now-playing-service 修改，文件内已保留原始署名。
