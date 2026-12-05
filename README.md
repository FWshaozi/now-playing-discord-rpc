# Now Playing → Discord Rich Presence

把 Now Playing（`http://localhost:9863`）的正在播放信息推送到 Discord 个人资料，
支持网易云 / QQ / 酷狗 / 酷我 / 汽水 / 全民K歌 六个平台，按平台自动切换 Discord 应用。

## 文件说明

| 文件 | 作用 |
|---|---|
| `ncm_rpc.py` | 主程序（所有配置在文件顶部「配置区」） |
| `start_ncm.vbs` | **静默启动**：隐藏窗口运行主程序，等待 20 秒让 Discord 和 Now Playing 就绪 |
| `stop_ncm.cmd` | 停止正在运行的实例 |
| `view_log.cmd` | 实时查看今日日志（Ctrl+C 退出） |
| `install_autostart.vbs` | 安装开机自启（写入当前用户启动文件夹，**无需管理员**） |
| `uninstall_autostart.vbs` | 取消开机自启 |
| `logs\` | 日志目录，按日期分文件：`ncm_rpc-YYYYMMDD.log` |

## 日常使用

- 启动：双击 `start_ncm.vbs`
- 停止：双击 `stop_ncm.cmd`
- 排查问题：双击 `view_log.cmd`

手动调试时也可以直接用 `python ncm_rpc.py` 运行，此时日志输出到控制台，
不会写入 `logs` 目录（无控制台运行时才写文件）。

## 开机自启

双击 `install_autostart.vbs` 即可，会在
`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup` 下创建快捷方式，
登录后约 20 秒自动启动。取消自启运行 `uninstall_autostart.vbs`。

> 想改用「任务计划程序」也可以（支持失败重启、更抗清理），但创建登录触发器
> **需要管理员权限**：
> ```
> schtasks /Create /TN "NowPlaying Discord RPC" /SC ONLOGON /RL HIGHEST ^
>          /TR "wscript.exe \"D:\文档\ncm_rpc\start_ncm.vbs\"" /F
> ```
> 注意：**不要**做成 Windows 服务——服务运行在 Session 0，无法连接 Discord 的
> 用户会话 IPC 管道。

## 主要配置（`ncm_rpc.py` 顶部）

| 配置项 | 说明 |
|---|---|
| `PLATFORM_CLIENT_IDS` | 各平台对应的 Discord Application ID，决定状态栏显示「正在听 XXX」 |
| `SHOW_LYRIC_ON_HOVER` | 悬停封面时显示实时歌词还是专辑名 |
| `COVER_WAIT_TIMEOUT_SEC` | 封面等待上限（秒），超时回退为应用图标，避免错误封面久留 |
| `FALLBACK_COVER_ASSET` | 可选：Art Assets 兜底大图名称；留空则只显示应用图标 |
| `GAP_MAX_HOLD_SEC` | 切歌空档最多保留上一首卡片多久（秒），`0` 表示永不超时 |
| `SWITCH_GRACE_SEC` | 状态检测防抖时间（秒） |
| `ENABLE_FILE_LOG` | 无控制台运行时是否写日志文件 |

## 依赖

```
pip install pypresence requests
```

当前机器上的依赖装在：`%LOCALAPPDATA%\Python\pythoncore-3.15-64`（Python 3.15）。
