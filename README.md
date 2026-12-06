# Now Playing → Discord Rich Presence

把电脑上正在播放的歌，变成 Discord 个人资料里的一张动态卡片。</br>
歌名、歌手、专辑封面、实时进度条，鼠标悬停封面还能看到「正在唱的那一句」。

![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

支持 **网易云音乐 / QQ音乐 / 酷狗音乐 / 酷我音乐 / 汽水音乐 / 全民K歌**，
根据当前播放的平台自动切换对应的 Discord 应用，状态栏会正确显示「正在听 网易云音乐」。

## 长什么样

> 🎧 **正在听 网易云音乐**
>
> **清明上河图**
> 李玉刚
>
> ━━━━━━━━━━●───────────── 3:56 / 4:00
>
> ♪ 我在这里等着你回来

<img width="272" height="111" alt="image" src="https://github.com/user-attachments/assets/f1c7f2df-203a-4f31-8bd2-d3895f6ee253" />


## 特性

- **六个平台自动切换** — 不用手动选，换播放器时 Discord 应用跟着换
- **进度条显示** — 直接读 Windows 系统媒体控件的时间轴，不受播放器自身计时器漂移影响
- **悬停歌词** — 显示当前这句，随进度滚动；切歌瞬间不会串成上一首的词
- **专辑图** — 切歌时先撤图、确认归属后再显示，宁可短暂显示图标也不显示上一首的封面
- **占用低** — 无控制台窗口，按天写日志，可一键开机自启

## 测试过的平台

| 平台 | 客户端版本 | 状态 |
|---|---|---|
| 网易云音乐 | `2.10.3` | ✅ 已实测 |
| QQ 音乐 | `2282` | ✅ 已实测 |
| 酷狗音乐 | `v20132` | ✅ 已实测 |
| 酷我音乐 | — | 未实测 |
| 汽水音乐 | — | 未实测 |
| 全民K歌 | — | 未实测 |

> 「已实测」表示该版本下的歌词、进度、封面、暂停与切歌行为都验证过。
> 其余三个平台已接入并配置好 Discord 应用切换，但尚未在实机上完整验证，
> 遇到问题欢迎提 Issue 并附上日志。

## 快速开始

### 1. 准备环境

| 需要 | 说明 |
|---|---|
| Windows 10 / 11 | — |
| Python 3.9+ | 安装时记得勾选 `Add Python to PATH` |
| [Now Playing](https://github.com/Widdit/now-playing-service) | 需保持运行，默认地址 `http://localhost:9863` |
| Discord 桌面客户端 | 需已登录（网页版不行） |

```bash
pip install pypresence requests pycryptodome
```

<details>
<summary>可选：安装 SMTC 支持（让进度条更准，推荐）</summary>

```bash
pip install winrt-runtime winrt-Windows.Media.Control winrt-Windows.Media ^
            winrt-Windows.Foundation winrt-Windows.Storage.Streams ^
            winrt-Windows.Foundation.Collections
```

装了就会自动启用；不装也能正常用，进度条改由 Now Playing 提供（会有几秒到十几秒的漂移）。
</details>

### 2. 下载

把仓库里的这 4 个 Python 文件放到同一个文件夹：

```
ncm_rpc.py          主程序
lyric_provider.py   歌词检索
smtc_source.py      进度读取（可选依赖 winrt）
cover_provider.py   封面检索
```

### 3. 填入你自己的 Discord Application ID

> ⚠️ **必填  `ncm_rpc.py` 内的 Client ID 字段，不填无法运行。**
> 若有多个 Discord 账号都想实现该效果，则每个 Discord 账号都需要创建 Discord Application 。 Discord Application ID 必须对应的是同一个账户，不能混用！

Discord 状态栏里的「正在听 XXX」来自 Application 的**名称**，这个名称无法动态修改，
所以想按平台显示不同名字，就得一个平台建一个 Application：

1. 打开 [Discord Developer Portal](https://discord.com/developers/applications) → **New Application**
2. 名称填你想显示的文字（如 `网易云音乐`），可在 **General Information** 顺手传个图标
3. 复制 **Application ID**，填进 `ncm_rpc.py` 顶部：

```python
PLATFORM_CLIENT_IDS = {
    "netease": "你的网易云应用ID",
    "qq":      "你的QQ音乐应用ID",
    "kugou":   "你的酷狗应用ID",
    "kuwo":    "你的酷我应用ID",
    "soda":    "你的汽水应用ID",
    "wesing":  "你的全民K歌应用ID",
}
DEFAULT_CLIENT_ID = "兜底应用ID"   # 未单独配置的平台用它
```

> 懒得建六个？只填 `DEFAULT_CLIENT_ID` 即可，所有平台都显示同一个名字。

### 4. 启动

双击 `start_ncm.vbs`（无窗口后台运行，会自动等 20 秒让 Discord 和 Now Playing 就绪）。

想调试就直接 `python ncm_rpc.py`，此时日志输出到控制台。

## 日常使用

| 文件 | 作用 |
|---|---|
| `start_ncm.vbs` | 启动（静默、单实例保护） |
| `stop_ncm.cmd` | 停止 |
| `view_log.cmd` | 查看今天的日志 |
| `install_autostart.vbs` | 开机自启（写入当前用户启动项，无需管理员） |
| `uninstall_autostart.vbs` | 取消开机自启 |

日志在 `logs/` 目录按天存放，缓存自动生成在 `lyric_cache/`。

## 常见问题

<details>
<summary><b>封面一直显示应用图标，没有专辑图</b></summary>

封面默认完全不用 Now Playing 的数据，而是按「歌名 + 歌手」到网易云 / QQ / 酷我 / iTunes 检索，
相似度达 85 分才采用。冷门歌、日文歌、纯音乐可能搜不到，此时就只显示应用图标 —— 这是预期行为，
避免使用一张可能错误的图。

若想改回用 Now Playing 的封面：`COVER_SOURCE_MODE = "auto"`。
</details>

<details>
<summary><b>没有歌词 / 显示「纯音乐，请欣赏」</b></summary>

歌词同样只按歌名+歌手检索，三个源（网易云 / QQ / LRCLIB）都没有匹配时才判定为纯音乐。
若确认这首歌有歌词却搜不到，可切换 `LYRIC_SOURCE_MODE = "hybrid"` 或 `"nowplaying"` 试试。
</details>

<details>
<summary><b>进度条和播放器对不上</b></summary>

先确认装了 SMTC 依赖（见上面「可选」），启动日志里应出现：

```
[进度] 已启用 SMTC 精确进度
```

酷狗不上报时间轴，位置只能用 Now Playing 的值；网易云需要通过 InfLink 等插件恢复 SMTC 输出。
</details>

<details>
<summary><b>状态栏名字不对 / 想改显示的平台名</b></summary>

名字来自 Discord Application 的名称，改 Application 名即可，本程序无法动态修改。
</details>

<details>
<summary><b>歌词悬停刷新有延迟</b></summary>

Discord 对卡片更新有频率限制（约每 20 秒 5 次），这是平台限制，无法绕过。
</details>

## 配置项

常用项在 `ncm_rpc.py` 顶部，改完重启生效。

| 配置项 | 默认 | 说明 |
|---|---|---|
| `BASE_URL` | `http://localhost:9863` | Now Playing 服务地址 |
| `SHOW_LYRIC_ON_HOVER` | `True` | 悬停显示歌词；关掉则显示专辑名 |
| `NO_LYRIC_HOVER_TEXT` | `"纯音乐，请欣赏"` | 确认无歌词时的悬停文案，留空则显示专辑名 |
| `LYRIC_SOURCE_MODE` | `"builtin"` | `builtin` 内置三源 / `nowplaying` 旧接口 / `hybrid` 内置优先再回退 |
| `POSITION_SOURCE` | `"auto"` | `auto` 优先 SMTC / `smtc` 只用 SMTC / `nowplaying` 关闭 SMTC |
| `COVER_SOURCE_MODE` | `"search"` | `search` 只信自有源 / `auto` 优先 Now Playing / `off` 只用 Now Playing |
| `FALLBACK_COVER_ASSET` | `""` | 无封面时的兜底大图名称（需先在 Developer Portal 上传 Art Asset） |
| `COVER_WAIT_TIMEOUT_SEC` | `10` | 等封面的上限，超时先显示应用图标 |
| `GAP_MAX_HOLD_SEC` | `1800` | 切歌空档最多保留上一首卡片多久，`0` 表示不超时 |
| `SWITCH_GRACE_SEC` | `3.0` | 状态检测防抖时间 |
| `LYRIC_CACHE_DIR` | `"lyric_cache"` | 缓存目录 |
| `LYRIC_NEGATIVE_TTL` | `1800` | 「确认无歌词」的缓存有效期（秒） |

<details>
<summary>进阶项</summary>

| 配置项 | 默认 | 说明 |
|---|---|---|
| `SMTC_REFRESH_SEC` | `5.0` | 重新枚举 SMTC 会话的间隔 |
| `SMTC_TITLE_MIN_SCORE` | `70` | SMTC 会话歌名校验阈值，防止读到别的播放器 |
| `SMTC_MAX_EXTRAPOLATE_SEC` | `5.0` | 位置外推上限，超过认为 SMTC 已停止刷新 |
| `POS_FREEZE_LIMIT` | `3` | 连续多少次位置不变才判定为真暂停 |
| `PLATFORM_REFRESH_SEC` | `30` | 轮询当前平台的间隔 |
| `ENABLE_FILE_LOG` | `True` | 无控制台运行时是否写日志 |
| `LYRIC_REQUEST_TIMEOUT` | `(3, 8)` | 歌词请求超时（连接, 读取） |
</details>

## 数据来源

三条链路都**只把 Now Playing 当作播放状态与关键词的来源**，歌曲内容自己查：

| 内容 | 来源 | 说明 |
|---|---|---|
| 进度 / 播放状态 / 专辑 | Windows SMTC，缺失时用 Now Playing | 逐字段择优 |
| 歌词 | 网易云 → QQ 音乐 → LRCLIB | 相似度 85 分以上才采用 |
| 封面 | 网易云 / QQ / 酷我 / iTunes | 优先当前平台的源，自动竞争选优 |

这样做的原因：Now Playing 在切歌瞬间只更新歌名和歌手，歌曲 id、专辑、封面可能还停留在上一首，
直接采信会出现「曲对词不对」「封面是上一首」这类问题。
详细说明见 Release Notes。

## 已知限制

- 冷门 / 日文 / 纯音乐可能检索不到歌词或封面，此时显示应用图标或不显示歌词
- Discord 卡片更新有频率限制（约 20 秒 5 次）
- 酷狗音乐不上报 SMTC 时间轴，进度只能用 Now Playing 的值
- 网易云音乐不通过 SMTC 提供总时长，总时长取 Now Playing 的值
- 外部接口均非官方 API，平台调整时可能失效（可用上面的模式开关回退）

## 致谢

- [Widdit/now-playing-service](https://github.com/Widdit/now-playing-service) / [frontend](https://github.com/Widdit/now-playing-frontend) — 播放信息与上游能力
- [WXRIW/Lyricify-Lyrics-Helper](https://github.com/WXRIW/Lyricify-Lyrics-Helper) — 网易云 EAPI 签名算法原始实现（Apache-2.0）
- [LRCLIB](https://lrclib.net) — 开放歌词接口
- [pywinrt](https://github.com/pywinrt/pywinrt) — Windows Runtime 的 Python 绑定
- [iTunes Search API](https://performance-partners.apple.com/search-api) — 封面补充来源
- [pypresence](https://github.com/qwertyquerty/pypresence) — Discord IPC 封装

## 许可证

基于 [MIT License](LICENSE) 开源，可自由使用、修改与分发。
`lyric_provider.py` 中移植的网易云 EAPI 签名算法源自 WXRIW/Lyricify-Lyrics-Helper（Apache-2.0）
经 Widdit/now-playing-service 修改，文件内已保留原始署名。

## 声明

本项目是第三方工具，仅通过 Now Playing 提供的本地 API 读取播放信息，
与 Now Playing 作者无隶属关系，也未获官方背书；「Now Playing」名称与图标归其作者所有。
