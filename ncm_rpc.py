import os
import re
import sys
import time
import requests
from pypresence import Presence

try:
    from lyric_provider import LyricProvider
    LYRIC_PROVIDER_IMPORT_ERROR = ""
except Exception as _e:  # 模块缺失/依赖异常时不让整个脚本崩溃，运行时再降级
    LyricProvider = None
    LYRIC_PROVIDER_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

try:
    from smtc_source import SmtcReader, WINRT_AVAILABLE, WINRT_IMPORT_ERROR
except Exception as _e:  # 未安装 winrt 时退回 Now Playing 的进度
    SmtcReader = None
    WINRT_AVAILABLE = False
    WINRT_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

try:
    from cover_provider import CoverProvider
    COVER_PROVIDER_IMPORT_ERROR = ""
except Exception as _e:  # 封面补全失败不影响主功能
    CoverProvider = None
    COVER_PROVIDER_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

# ==================== 配置区 ====================
BASE_URL = "http://localhost:9863"
SHOW_LYRIC_ON_HOVER = True   # True: 悬停封面显示实时歌词; False: 显示专辑名
NO_LYRIC_HOVER_TEXT = "纯音乐，请欣赏"  # 歌词功能开启但该歌曲无歌词时的悬停文案；留空 "" 则回退显示专辑名
# 歌词来源：builtin=内置网易云/QQ/LRCLIB 独立搜索（默认，规避 Now Playing 切歌错位）；
#           nowplaying=沿用 /api/lyric 旧逻辑；hybrid=内置优先，全部失败时回退 /api/lyric
LYRIC_SOURCE_MODE = "builtin"
LYRIC_CACHE_DIR = "lyric_cache"   # 磁盘歌词缓存目录（相对于脚本所在目录）
LYRIC_NEGATIVE_TTL = 1800         # “无歌词”负面缓存有效期（秒），期内不重复请求
LYRIC_REQUEST_TIMEOUT = (3, 8)    # 歌词请求的（连接超时, 读取超时）秒
LYRIC_DISK_CACHE = True           # 是否启用磁盘缓存
SWITCH_GRACE_SEC = 3.0       # 切歌/状态检测防抖缓冲时间（秒），缓冲期内的状态波动直接忽略
POS_HISTORY_MAX = 6          # 播放位置滑动窗口大小（约覆盖 6 个轮询周期），用于推断真实播放/暂停
POS_FREEZE_LIMIT = 3         # 连续多少次位置不变才认定为真实暂停（更短的冻结视为音量0等抖动，继续当播放）
# 进度来源：auto=优先用 SMTC 真实进度、失败回退 Now Playing；smtc=只用 SMTC；nowplaying=只用 Now Playing
POSITION_SOURCE = "auto"
SMTC_REFRESH_SEC = 5.0       # 重新枚举 SMTC 会话的间隔（秒）
SMTC_TITLE_MIN_SCORE = 70    # SMTC 会话歌名校验阈值，防止读到别的播放器/残留会话
SMTC_MAX_EXTRAPOLATE_SEC = 5.0  # 位置外推上限（秒），超过认为 SMTC 已停止刷新
# 封面补全：Now Playing 给的是占位图/空/残留时，自行到多平台检索真实封面
COVER_ENRICH_ENABLED = True
# "search" = 完全不采用 Now Playing 的封面，一律用自有源检索（最稳，推荐）
# "auto"   = Now Playing 封面可用就用，不可用才检索
# "off"    = 只用 Now Playing 的封面，不做任何检索
COVER_SOURCE_MODE = "search"
GAP_MAX_HOLD_SEC = 1800      # 切歌空档最多保留上一首卡片多久（秒），超时降级为仅显示应用名；0 = 永不超时
PLATFORM_REFRESH_SEC = 30    # 轮询 /api/settings/general 检测当前平台的间隔（秒）
COVER_WAIT_TIMEOUT_SEC = 10  # 新歌封面等待时限（秒）：超时仍未就绪就回退为默认图标，避免错误封面久留
FALLBACK_COVER_ASSET = ""    # 可选：在 Developer Portal 的 Rich Presence Art Assets 里上传兜底大图后填其名称；留空则只显示应用图标
PLACEHOLDER_COVER_KEYS = ("spotify_no_cover", "no_cover")  # 后端兜底占位图的 URL 关键字，命中即视为无效封面
ENABLE_FILE_LOG = True       # 无控制台运行（pythonw/.vbs 隐藏启动）时，把输出写入 logs 目录，便于排查问题
LOG_DIR_NAME = "logs"        # 日志目录名（位于脚本所在目录）

# Discord Application 的 Client ID 按平台填写。
# 使用方法：在 https://discord.com/developers/applications 为每个平台各创建一个 Application，
# Application 的 Name 会直接显示为 Discord 状态栏上的“正在听 XXX”，
# 然后把各应用的 Application ID 填入下表。未填写的平台会回退到 DEFAULT_CLIENT_ID。
PLATFORM_CLIENT_IDS = {
    "netease": "",   # 网易云音乐
    "qq": "",        # QQ音乐
    "kugou": "",     # 酷狗音乐
    "kuwo": "",      # 酷我音乐
    "soda": "",      # 汽水音乐
    "wesing": "",    # 全民K歌
}
DEFAULT_CLIENT_ID = ""  # 兜底 Application（如原来的“网易云音乐”应用）

# 平台标识 -> 中文展示名（日志用）
PLATFORM_NAMES = {
    "netease": "网易云音乐",
    "qq": "QQ音乐",
    "kugou": "酷狗音乐",
    "kuwo": "酷我音乐",
    "soda": "汽水音乐",
    "wesing": "全民K歌",
}
# ================================================


def setup_file_logging():
    """无控制台启动（pythonw 等）时把输出重定向到日志文件。

    pythonw 下 sys.stdout / sys.stderr 均为 None，print 的内容会被直接丢弃，
    出错时无从排查。这里改为按日期写入 logs 目录，console 运行方式不受影响。
    """
    if not ENABLE_FILE_LOG or sys.stdout is not None:
        return None
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        log_dir = os.path.join(base_dir, LOG_DIR_NAME)
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, time.strftime("ncm_rpc-%Y%m%d.log"))
        # buffering=1 即行缓冲，保证日志可实时 tail，且进程被强杀时不至于丢太多
        log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = log_file
        sys.stderr = log_file
        print(f"\n===== 启动 {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
        return log_file
    except Exception:
        # 日志初始化失败不应影响主功能，退回静默
        return None


def parse_lrc(lrc_text: str):
    """解析 LRC 文本，返回按时间戳排序的 [(毫秒, 歌词)]。

    一行可以带多个时间戳（重复段落的标准写法），例如：
        [02:31.99][00:55.91]我们太倔强 连天都不忍 再反对
    需要为每个时间戳各生成一条记录，并且只把最后一个时间戳之后的内容
    当作歌词正文；否则第二个时间戳会残留在歌词里显示出来。
    """
    if not lrc_text:
        return []
    tag_pattern = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
    lines = []
    for line in lrc_text.splitlines():
        s = line.strip()
        stamps = []
        pos = 0
        while True:
            m = tag_pattern.match(s, pos)
            if not m:
                break
            stamps.append(m)
            pos = m.end()
        if not stamps:
            continue
        text = s[pos:].strip()
        if not text:
            continue
        for m in stamps:
            mins, secs, frac = m.groups()
            if frac:
                # 2 位是百分之一秒，3 位是毫秒，1 位按十分之一秒处理
                ms = int(frac) * (10 ** (3 - len(frac)))
            else:
                ms = 0
            total_ms = (int(mins) * 60 + int(secs)) * 1000 + ms
            lines.append((total_ms, text))
    lines.sort(key=lambda x: x[0])
    return lines


def get_current_lyric(lrc_lines, pos_ms: int) -> str:
    current = ""
    for ts, text in lrc_lines:
        if pos_ms >= ts:
            current = text
        else:
            break
    return current


def clamp_field(value, fallback: str, min_len: int = 2, max_len: int = 128) -> str:
    """Discord 要求 details/state 非空且至少 2 个字符。
    空值用占位文案兜底；内容过短（如单字歌名《旭》）用尾部空格补齐，不丢弃原内容。
    实测 Discord 的字符计数包含尾部空格，因此补齐后的字段能通过校验且视觉上看不出差别。"""
    text = str(value).strip() if value is not None else ""
    if not text:
        text = fallback
    if len(text) < min_len:
        text = text + " " * (min_len - len(text))
    return text[:max_len]


def connect_discord(client_id: str):
    while True:
        try:
            rpc = Presence(client_id)
            rpc.connect()
            print(f"[OK] 已成功连接至 Discord 客户端 (Client ID: {client_id})")
            return rpc
        except Exception as e:
            print(f"[等待] 未检测到 Discord 客户端 ({e})，3秒后重试...")
            time.sleep(3)


def check_player_connected() -> bool:
    """调用 /api/query/isConnected 检测播放器是否已打开"""
    try:
        res = requests.get(f"{BASE_URL}/api/query/isConnected", timeout=1.5).json()
        return bool(res.get("data", False))
    except Exception:
        return False


def detect_platform() -> str:
    """调用 /api/settings/general 读取当前检测平台，失败时返回空字符串"""
    try:
        res = requests.get(f"{BASE_URL}/api/settings/general", timeout=2).json()
        platform = res.get("platform", "")
        if isinstance(platform, str):
            return platform.strip()
    except Exception:
        pass
    return ""


def should_init_cover_provider(mode: str, enabled: bool = None) -> bool:
    """是否需要初始化多源封面补全器。

    单独抽出来是为了可被测试直接覆盖：曾经这里的判断只认 "auto"，
    而默认值改成 "search" 之后补全器就再也不会初始化，search 模式静默失效、
    又退回去用 Now Playing 那张可能错误的封面。
    """
    if enabled is None:
        enabled = COVER_ENRICH_ENABLED
    return bool(enabled) and mode in ("auto", "search")


def resolve_client_id(platform: str) -> str:
    """根据平台返回对应的 Client ID，未配置则回退到默认应用"""
    cid = PLATFORM_CLIENT_IDS.get(platform, "")
    return cid if cid else DEFAULT_CLIENT_ID


def cover_identity(cover: str) -> str:
    """把封面 URL 归一化成“图片身份”，用于判断两张图是否其实是同一张。

    网易云等平台会在 p1/p2/p3.music.126.net 等多个 CDN 节点之间轮换，
    同一个封面文件的完整 URL 会不同；Now Playing 还常追加 ?param=500y500。
    只比较整条 URL 会漏判，因此这里剥离协议、主机名和查询参数，只保留路径。
    """
    if not cover or not isinstance(cover, str):
        return ""
    s = cover.strip()
    # 去掉协议
    for prefix in ("https://", "http://"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    # 去掉查询/锚点
    for sep in ("?", "#"):
        idx = s.find(sep)
        if idx != -1:
            s = s[:idx]
    # 去掉主机名，保留路径
    slash = s.find("/")
    if slash != -1:
        s = s[slash:]
    return s.lower()


def _identity_norm(text) -> str:
    """轻量归一化：全角转半角、小写、去首尾空白、折叠连续空白、括号统一。

    只用于生成歌曲身份键，不追求与歌词匹配算法完全一致。
    """
    if text is None:
        return ""
    s = str(text).lower()
    # 全角 ASCII（！-～）与全角空格转半角，避免“ＡＢＣ”与“abc”被判成两首歌
    out = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif ch == "\u3000":
            out.append(" ")
        else:
            out.append(ch)
    s = "".join(out)
    for a, b in (("（", "("), ("）", ")"), ("【", "("), ("】", ")"),
                 ("[", "("), ("]", ")"), ("「", "("), ("」", ")")):
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def song_key(title: str, artist: str) -> str:
    """歌曲身份键：用歌名+歌手，而不用 Now Playing 的 id。

    实测 Now Playing 在切歌瞬间 title/author 会立刻更新，但 id、专辑、封面
    仍停留在上一首（上游 Bug）。因此凡是“是否换歌”的判断都不能依赖 id，
    否则会把上一首的封面当成新歌的封面直接放行。
    """
    return _identity_norm(title) + "|" + _identity_norm(artist or "")


def cover_is_usable(cover: str, prev_cover: str, prev_album: str, album: str,
                    same_song: bool = False, same_id: bool = False,
                    allow_reuse: bool = False) -> bool:
    """判断封面 URL 是否可用于展示。

    过滤四类无效封面：
      1. 空值或非 http(s) 地址；
      2. 超出 Discord 长度限制的地址；
      3. 后端兜底占位图（如 spotify_no_cover.jpg）；
      4. 与上一首是同一张图，但无法确认它属于本曲——说明是上一首残留。

    same_song=True（同一首歌，按歌名+歌手判定）时跳过第 4 条：同一首歌内部
    专辑名可能在 SMTC 与 Now Playing 之间波动，封面相同是正常的。

    比较用的是 cover_identity() 归一化后的图片身份，因此 p1/p2/p3 这类
    CDN 主机轮换、以及 ?param=500y500 这类型参数不会造成漏判。

    第 4 条的三种情况（仅当歌名+歌手已变化时才会走到这里）：

      allow_reuse=True   补全结果。它是按新歌的标题/歌手重新检索并打分得来的，
                         图片相同说明“同专辑不同曲”，属于合法复用。
      same_id=True       歌名变了但 id 没变 —— 上游切歌时只更新 title/author，
                         专辑和封面仍是上一首的。此时专辑名也等于上一首，
                         若不看 id 就会被误判成“同专辑复用”。直接判为残留。
      其余               专辑名双方已知且相同 → 同专辑复用；否则判为残留。
    """
    if not cover or not isinstance(cover, str):
        return False
    if not cover.startswith(("http://", "https://")) or len(cover) > 256:
        return False
    lowered = cover.lower()
    if any(key in lowered for key in PLACEHOLDER_COVER_KEYS):
        return False
    if same_song:
        return True
    prev_id = cover_identity(prev_cover)
    if prev_id and cover_identity(cover) == prev_id:
        if allow_reuse:
            return True
        if same_id:
            return False
        if album and prev_album and album == prev_album:
            return True
        return False
    return True


def infer_playing(history, song_id, pos_sec, raw_paused):
    """根据播放位置历史推断“是否真的在播放”。

    背景：应用内音量为 0 时，Now Playing 后端的 isPaused 会在 true/false 间反复横跳，
    且会连续 2-3 轮冻结 seekbar 位置后又恢复走动（实测同歌 vol=0：pos 14 冻 3 轮后继续涨到 18）。
    因此既不能盲信 isPaused，也不能只看相邻两轮，否则会把这种短暂冻结误判成暂停。
    判定规则：
      - 最近连续 POS_FREEZE_LIMIT 次采样位置完全相同，才认定为真实暂停；
      - 否则只要窗口内出现过“位置增长”，就判在播放（容忍随后若干轮的位置冻结）；
      - 切歌（song_id 变化）清空历史，样本不足时退回后端 isPaused。
    返回 (是否播放, 更新后的历史)。
    """
    now = time.time()
    # 只保留当前这首歌的历史，切歌即清空，避免把上一首末尾与新歌开头误判成倒退
    history = [(sid, pos, ts) for (sid, pos, ts) in history if sid == song_id]
    history.append((song_id, pos_sec, now))
    if len(history) > POS_HISTORY_MAX:
        history = history[-POS_HISTORY_MAX:]

    if len(history) < 2:
        # 样本不足时退回后端原始状态
        return (not raw_paused), history

    # 最近连续多少次采样位置冻在同一个值
    freeze_count = 1
    last_pos = history[-1][1]
    for i in range(len(history) - 2, -1, -1):
        if history[i][1] == last_pos:
            freeze_count += 1
        else:
            break
    if freeze_count >= POS_FREEZE_LIMIT:
        return False, history

    # 窗口内是否出现过位置增长（同一首歌、时间与位置都向后）
    for i in range(1, len(history)):
        _, prev_pos, prev_ts = history[i - 1]
        _, cur_pos, cur_ts = history[i]
        if cur_ts > prev_ts and cur_pos > prev_pos:
            return True, history

    # 尚未观察到增长、也没达到冻结阈值：信任后端原始状态
    return (not raw_paused), history


class RpcManager:
    """按平台管理 Discord Presence 连接，平台变化时热切换"""

    def __init__(self, initial_platform: str):
        self.platform = initial_platform
        self.client_id = resolve_client_id(initial_platform)
        self.rpc = connect_discord(self.client_id)

    def switch_if_needed(self, platform: str) -> bool:
        """平台对应的 Client ID 变化时，断开旧连接并用新应用重连。返回是否发生了重连"""
        if not platform or platform == self.platform:
            return False
        new_client_id = resolve_client_id(platform)
        if new_client_id == self.client_id:
            # 同一应用覆盖多个平台（例如没配置新平台回退默认），只记录平台即可
            self.platform = platform
            return False
        print(f"[切换] 平台变化: {PLATFORM_NAMES.get(self.platform, self.platform)} "
              f"-> {PLATFORM_NAMES.get(platform, platform)}，重新连接 Discord 应用...")
        try:
            self.rpc.clear()
            self.rpc.close()
        except Exception:
            pass
        self.platform = platform
        self.client_id = new_client_id
        self.rpc = connect_discord(new_client_id)
        return True

    def reconnect(self):
        """Discord IPC 异常断开后的重连（沿用当前 Client ID）"""
        try:
            self.rpc.close()
        except Exception:
            pass
        self.rpc = connect_discord(self.client_id)

    def update(self, **kwargs):
        self.rpc.update(**kwargs)

    def clear(self):
        self.rpc.clear()


def main():
    setup_file_logging()

    try:
        from pypresence.types import ActivityType
        extra_kwargs = {"activity_type": ActivityType.LISTENING}
    except Exception:
        extra_kwargs = {}

    # 首次先探测平台，再连接对应的 Discord 应用
    platform = detect_platform()
    if platform:
        print(f"[信息] 当前平台: {PLATFORM_NAMES.get(platform, platform)}")

    # 未配置任何 Client ID 时给出明确提示，否则只会一直卡在“等待 Discord 客户端”
    if not resolve_client_id(platform):
        print("[错误] 尚未配置 Discord Application ID。")
        print("       请编辑本文件顶部 PLATFORM_CLIENT_IDS / DEFAULT_CLIENT_ID 后重新启动。")
        print("       创建方法见 README.md 的「Discord Application 配置」一节。")
        return

    rpc_mgr = RpcManager(platform)

    # SMTC 精确进度（可选依赖 winrt；不可用时自动退回 Now Playing 的计时器）
    smtc_reader = None
    if POSITION_SOURCE in ("auto", "smtc"):
        if SmtcReader is None or not WINRT_AVAILABLE:
            print(f"[进度] SMTC 不可用（{WINRT_IMPORT_ERROR}），使用 Now Playing 的进度")
        else:
            try:
                smtc_reader = SmtcReader(
                    refresh_sec=SMTC_REFRESH_SEC,
                    title_min_score=SMTC_TITLE_MIN_SCORE,
                    max_extrapolate_sec=SMTC_MAX_EXTRAPOLATE_SEC,
                )
                print("[进度] 已启用 SMTC 精确进度")
            except Exception as e:
                print(f"[进度] SMTC 初始化失败，使用 Now Playing 的进度: {e}")
                smtc_reader = None

    # 封面补全器（独立工作线程 + 独立缓存目录，不影响歌词链路）
    cover_provider = None
    if should_init_cover_provider(COVER_SOURCE_MODE):
        if CoverProvider is None:
            print(f"[封面] 封面模块不可用（{COVER_PROVIDER_IMPORT_ERROR}），只用 Now Playing 的封面")
        else:
            try:
                cover_provider = CoverProvider(
                    cache_dir=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                           LYRIC_CACHE_DIR, "covers"),
                    timeout=LYRIC_REQUEST_TIMEOUT,
                    disk_cache=LYRIC_DISK_CACHE,
                )
                _mode_desc = {"search": "仅用自有源，不采用 Now Playing 的封面",
                              "auto": "Now Playing 不可用时才检索",
                              "off": "仅用 Now Playing 的封面"}
                print(f"[封面] 已启用多源封面补全（网易云/QQ/酷我/iTunes）"
                      f"｜模式: {COVER_SOURCE_MODE}"
                      f"（{_mode_desc.get(COVER_SOURCE_MODE, COVER_SOURCE_MODE)}）")
            except Exception as e:
                print(f"[封面] 封面模块初始化失败，只用 Now Playing 的封面: {e}")
                cover_provider = None

    # 独立歌词提供器（网易云/QQ/LRCLIB 三源，异步工作线程，不阻塞主循环）
    lyric_cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), LYRIC_CACHE_DIR)
    lyric_provider = None
    if LYRIC_SOURCE_MODE in ("builtin", "hybrid"):
        if LyricProvider is None:
            print(f"[歌词] 歌词模块不可用（{LYRIC_PROVIDER_IMPORT_ERROR}），退回 Now Playing 接口")
        else:
            try:
                lyric_provider = LyricProvider(
                    cache_dir=lyric_cache_path,
                    timeout=LYRIC_REQUEST_TIMEOUT,
                    negative_ttl=LYRIC_NEGATIVE_TTL,
                    disk_cache=LYRIC_DISK_CACHE,
                )
                print(f"[歌词] 已启用内置歌词源（模式: {LYRIC_SOURCE_MODE}）")
            except Exception as e:
                print(f"[歌词] 内置歌词源初始化失败，回退 Now Playing 接口: {e}")
                lyric_provider = None

    # 状态记录：
    # 'NONE'(无状态/播放器关闭) | 'IDLE'(仅显示应用名) | 'PLAYING'(完整卡片+进度条)
    # 'PAUSED'(暂停：冻结的完整卡片) | 'GAP'(切歌空档：保留上一首冻结卡片)
    current_mode = "NONE"
    last_song_id = None
    last_song_key = None     # 上一次下发卡片时的歌曲身份键（歌名+歌手），比 id 可靠
    lyric_song_id = None     # 当前 cached_lrc 所属歌曲的 id，与卡片状态解耦，防止暂停切歌后歌词不刷新
    lyric_sig = None         # 内置歌词源当前请求的歌曲签名（title|artist），避免重复入队
    lyric_loaded = False     # 当前 cached_lrc 是否已由内置源填充
    lyric_no_lyric = False   # 内置源/兜底已确认该首歌确实无歌词（用于区分“加载中”）
    lyric_state_changed = False  # 歌词状态刚变化，需要强制重发一次卡片
    np_lyric_song_id = None  # hybrid 回落时，已向 /api/lyric 取过的歌曲 id
    smtc_logged_song = None  # 上一次打印进度偏差时的歌曲 id（避免刷屏）
    smtc_logged_drift = 0    # 上一次打印时的偏差（毫秒）
    expected_start_ts = 0
    cached_lrc = []
    pause_since = None      # 进入暂停/切歌空档的时间戳（防抖用）
    gap_since = None        # 进入 GAP 的时间戳（30 分钟兜底用）
    last_card_payload = None  # 最近一次完整卡片参数，进入空档时用于冻结重发
    last_platform_check = 0.0
    # 封面状态：'ready'(可用) | 'waiting'(等待就绪) | 'fallback'(已回退默认图标)
    cover_mode = "ready"
    cover_pending_since = None  # 开始等待当前歌曲封面的时间戳
    cover_eval_song = None      # 已校验过封面的歌曲身份键（歌名+歌手，非 id）
    last_good_cover = ""        # 上一首确认可用的封面，用于识别残留
    last_good_key = None        # last_good_cover 所属的歌曲身份键（同曲内跳过残留判定）
    last_good_id = None         # last_good_cover 所属的 NP id（用于识别“切歌但 id 未变”的陈旧数据）
    last_album = ""             # 上一首专辑名，用于识别残留
    pos_history = []            # 最近的 (song_id, pos_sec, wall_ts)，用于推断真实播放/暂停

    while True:
        try:
            # 0. 低频刷新当前平台，变化时热切换 Discord 应用
            if time.time() - last_platform_check >= PLATFORM_REFRESH_SEC:
                new_platform = detect_platform()
                if new_platform:
                    if new_platform != platform:
                        print(f"[信息] 平台切换为: {PLATFORM_NAMES.get(new_platform, new_platform)}")
                    platform = new_platform
                    if rpc_mgr.switch_if_needed(platform):
                        # 新 IPC 连接上没有旧卡片，重置状态机，本轮按当前播放状态强制重发
                        current_mode = "NONE"
                        last_song_id = None
                        lyric_song_id = None
                        pos_history = []
                        pause_since = None
                        gap_since = None
                last_platform_check = time.time()

            # 1. 先检查播放器是否打开
            if not check_player_connected():
                if current_mode != "NONE":
                    rpc_mgr.clear()
                    current_mode = "NONE"
                    last_song_id = None
                    lyric_song_id = None
                    pos_history = []
                    pause_since = None
                    gap_since = None
                    print("[状态] 播放器已关闭，清除 Discord 状态")
                time.sleep(2)
                continue

            # 2. 获取播放器与歌曲状态
            resp = requests.get(f"{BASE_URL}/api/query", timeout=2).json()
            player = resp.get("player", {})
            track = resp.get("track", {})

            has_song = player.get("hasSong", False)
            raw_paused = player.get("isPaused", True)
            title = track.get("title", "")
            author = track.get("author", "")
            song_id_now = str(track.get("id", ""))
            np_pos = int(player.get("seekbarCurrentPosition", 0))
            pos_now = np_pos
            # 不盲信 isPaused：应用内音量为 0 时后端会误报暂停，改用播放位置是否走动判定
            is_playing, pos_history = infer_playing(
                pos_history, song_id_now, np_pos, raw_paused)
            is_playing = is_playing and has_song

            # ---- SMTC 数据：逐字段择优，而非整个会话要么用要么不用 ----
            # 不同播放器上报能力差异很大：
            #   网易云=有位置/无时长/有专辑；QQ=位置+时长+专辑全有；酷狗=只有状态和歌名。
            # 因此按字段各自取最优，缺失的部分回退 Now Playing。
            smtc_pos_ms = None
            smtc_duration = 0
            smtc_album = ""
            smtc_app = ""
            if smtc_reader is not None and has_song and title:
                try:
                    st = smtc_reader.get_state(platform, title, author)
                except Exception:
                    st = None
                if st is not None:
                    # 1) 播放状态：SMTC 由播放器直接上报，比 NP 的 isPaused 可靠
                    #    （后者在应用内音量为 0 时会乱跳）
                    is_playing = bool(st.playing) and has_song
                    smtc_app = st.app
                    # 2) 位置：仅当该播放器确实上报时间轴且数据没过期
                    #    酷狗这类位置恒为 0 的会话已在 SmtcReader 里判定为无时间轴
                    if st.position is not None and not st.stale:
                        smtc_pos_ms = int(round(st.position * 1000))
                        pos_now = int(st.position)
                        drift_ms = smtc_pos_ms - np_pos * 1000
                        if (song_id_now != smtc_logged_song
                                or abs(drift_ms - smtc_logged_drift) >= 5000):
                            smtc_logged_song = song_id_now
                            smtc_logged_drift = drift_ms
                            print(f"[进度] SMTC {st.position:8.2f}s | NP {np_pos:5d}s | "
                                  f"偏差 {drift_ms/1000:+.1f}s | {st.app} "
                                  f"{'播放中' if st.playing else '暂停'}")
                    # 3) 时长：SMTC 更准（实测 QQ 歌曲 NP 报 300s，实际 226.8s）
                    if st.duration:
                        smtc_duration = int(round(st.duration))
                    # 4) 专辑：SMTC 通常更准（NP 有时为空或是错误合辑）
                    if st.album and st.album.strip():
                        smtc_album = st.album.strip()

            # 3. 情况 A：正在播放歌曲
            if is_playing:
                pause_since = None  # 重置暂停计时
                gap_since = None    # 重置空档计时
                song_id = str(track.get("id", ""))
                author = track.get("author", "未知歌手")
                # 专辑/时长按字段择优：SMTC 有就用 SMTC，否则用 Now Playing
                album = smtc_album or track.get("album", "")
                cover = track.get("cover", "")
                duration = smtc_duration or int(track.get("duration", 0))
                # 优先用 SMTC 的真实进度；拿不到时退回 Now Playing 的计时器
                pos_sec = pos_now

                # search 模式：彻底不采用 Now Playing 的封面。
                # 上游在切歌时会把 id/专辑/封面一起留在上一首，且没有可靠办法
                # 从字段层面分辨，因此改为只用我们自己的多源检索结果。
                cover_ignores_np = (COVER_SOURCE_MODE == "search" and cover_provider is not None)
                if cover_ignores_np:
                    cover = ""

                # 歌曲身份用「歌名+歌手」，不用 Now Playing 的 id：
                # 切歌瞬间 NP 的 id/专辑/封面可能仍是上一首的，只有 title/author 可靠。
                cur_key = song_key(title, author)
                is_new_song = (cur_key != cover_eval_song)
                # 同一首歌内部（专辑名可能在 SMTC 与 NP 之间波动）跳过残留判定
                cover_same_song = (cur_key == last_good_key)
                # id 是否原地未动：切歌时 id 不更新 = 上游数据整体陈旧（含封面、专辑）
                cover_same_id = bool(song_id) and (song_id == last_good_id)
                # 专辑冲突探针：SMTC 与 Now Playing 都给出专辑名却互相矛盾时，
                # NP 的封面多半属于它自己那份（陈旧的）专辑，不能再采信。
                # 这一条在“刚启动、还没有上一首基线”时同样有效。
                np_album_raw = track.get("album", "") or ""
                album_conflict = bool(smtc_album) and bool(np_album_raw) and \
                    _identity_norm(smtc_album) != _identity_norm(np_album_raw)
                cover_from_enrichment = False
                if album_conflict:

                    def _np_cover_ok(c):
                        return False       # 专辑冲突 → NP 的封面一律先不采信
                else:
                    def _np_cover_ok(c):
                        return cover_is_usable(c, last_good_cover, last_album, album,
                                               same_song=cover_same_song,
                                               same_id=cover_same_id)

                # 封面补全：NP 的封面是占位图/空/上一首残留时，向多源检索真实封面
                if cover_provider is not None and not _np_cover_ok(cover):
                    try:
                        rec = cover_provider.cached_record(title, author, platform)
                        if rec and rec.get("cover"):
                            # 补全结果是按新歌标题/歌手重新检索的，允许与上一首同图
                            # （同专辑不同曲），因此传 allow_reuse=True
                            if cover_is_usable(rec["cover"], last_good_cover, last_album,
                                               album, same_song=cover_same_song,
                                               same_id=cover_same_id, allow_reuse=True):
                                cover = rec["cover"]
                                cover_from_enrichment = True
                                if not smtc_album and rec.get("album"):
                                    album = rec["album"]
                                if not duration and rec.get("duration"):
                                    duration = int(rec["duration"])
                        elif rec is None:
                            # 尚未完成：投递任务，本次先不下发大图（避免沿用上一首封面）
                            cover_provider.request(title, author, platform)
                    except Exception as e:
                        print(f"[封面] 多源检索异常: {e}")

                # 换歌瞬间先撤下旧封面：在确认这张图属于新歌之前，一律不下发大图，
                # 宁可短暂显示应用图标，也不要挂着上一首的封面。
                if (is_new_song and not cover_same_song) or album_conflict:
                    if not cover_is_usable(cover, last_good_cover, last_album, album,
                                           same_song=False, same_id=cover_same_id,
                                           allow_reuse=cover_from_enrichment):
                        cover = ""
                        cover_from_enrichment = False

                if SHOW_LYRIC_ON_HOVER:
                    if lyric_provider:
                        # 内置歌词源：签名只依赖 title/author，与 Now Playing 可能错位的
                        # id/专辑/时长彻底解耦，从根上避免“曲对词不对”。
                        current_sig = LyricProvider.make_sig(title, author)
                        if current_sig != lyric_sig:
                            # 新歌（含暂停中切歌后恢复）：立即清空旧歌词并投递异步请求
                            lyric_sig = current_sig
                            cached_lrc = []
                            lyric_loaded = False
                            lyric_no_lyric = False
                            lyric_provider.request(title, author)
                        elif not lyric_loaded and not lyric_no_lyric:
                            # 尚未就绪：允许重试（provider 内部按 retry_interval 限速）
                            lyric_provider.request(title, author)

                        builtin_lrc = None
                        builtin_done = False
                        try:
                            rec = lyric_provider.cached_record(title, author)
                            if rec:
                                builtin_done = True
                                if rec.get("lrc"):
                                    builtin_lrc = rec["lrc"]
                        except Exception as e:
                            print(f"[歌词] 读取内置源结果异常: {e}")

                        if builtin_lrc:
                            if not lyric_loaded:
                                cached_lrc = parse_lrc(builtin_lrc)
                                lyric_loaded = True
                                lyric_no_lyric = False
                                lyric_state_changed = True
                                print(f"[歌词] 已就绪: {title} - {author}")
                        elif builtin_done:
                            # 三个内置源都确认拿不到可用歌词（或纯音乐）
                            if not lyric_no_lyric:
                                lyric_no_lyric = True
                                cached_lrc = []
                                lyric_state_changed = True
                                print(f"[歌词] 内置源无可用歌词: {title} - {author}")
                                # hybrid 模式：内置源全部失败才回退 Now Playing 接口
                                if LYRIC_SOURCE_MODE == "hybrid" and song_id != np_lyric_song_id:
                                    try:
                                        lrc_resp = requests.get(f"{BASE_URL}/api/lyric", timeout=2).json()
                                        if lrc_resp.get("hasLyric"):
                                            fallback = parse_lrc(lrc_resp.get("lrc", ""))
                                            # 仅在确实解析出内容时采用，避免又拿到空/错词
                                            if fallback:
                                                cached_lrc = fallback
                                                lyric_no_lyric = False
                                                print(f"[歌词] 内置源失败，已回退 Now Playing 接口: {title}")
                                    except Exception:
                                        pass
                                    np_lyric_song_id = song_id
                    elif song_id != lyric_song_id:
                        # nowplaying 模式：沿用 /api/lyric 旧逻辑（受上游错位影响）
                        try:
                            lrc_resp = requests.get(f"{BASE_URL}/api/lyric", timeout=2).json()
                            cached_lrc = parse_lrc(lrc_resp.get("lrc", "")) if lrc_resp.get("hasLyric") else []
                        except Exception:
                            cached_lrc = []
                        # 旧逻辑下一次取到空即视为无歌词，保持原有悬停表现
                        lyric_no_lyric = not cached_lrc
                        lyric_state_changed = True
                        lyric_song_id = song_id

                now = int(time.time())
                calc_start_ts = now - pos_sec

                # ---- 封面就绪检测（策略 1：卡片先出，封面后补；超时回退默认图标）----
                song_changed = cur_key != last_song_key
                prev_cover_mode = cover_mode
                if is_new_song:
                    # 换歌（含暂停状态下切歌后恢复播放）：用上一首的封面/专辑做残留比对。
                    # 身份键是「歌名+歌手」，因此即使 NP 的 id 没更新也能识别换歌。
                    cover_eval_song = cur_key
                    if cover_is_usable(cover, last_good_cover, last_album, album,
                                       same_song=False, same_id=cover_same_id,
                                       allow_reuse=cover_from_enrichment):
                        cover_mode = "ready"
                        cover_pending_since = None
                        last_good_cover = cover
                        last_good_key = cur_key
                        last_good_id = song_id
                        last_album = album
                    else:
                        cover_mode = "waiting"
                        cover_pending_since = now
                        print(f"[封面] 封面尚未就绪，先显示歌曲卡片，稍后自动补齐: {title}")
                elif cover_mode in ("waiting", "fallback"):
                    # waiting: 等 Now Playing 或补全结果；fallback: 超时后仍持续观察，
                    # 一旦补全结果迟到也应当补上（否则永远停在应用图标）
                    if cover_is_usable(cover, last_good_cover, last_album, album,
                                       same_song=cover_same_song, same_id=cover_same_id,
                                       allow_reuse=cover_from_enrichment):
                        recovered = (cover_mode == "fallback")
                        cover_mode = "ready"
                        cover_pending_since = None
                        last_good_cover = cover
                        last_good_key = cur_key
                        last_good_id = song_id
                        last_album = album
                        print(f"[封面] {'补全后恢复封面' if recovered else '封面已补齐'}: {title}")
                    elif cover_mode == "waiting" and cover_pending_since \
                            and now - cover_pending_since >= COVER_WAIT_TIMEOUT_SEC:
                        cover_mode = "fallback"
                        cover_pending_since = None
                        last_album = album
                        print(f"[封面] 等待 {COVER_WAIT_TIMEOUT_SEC} 秒仍未就绪，先回退为默认图标"
                              f"（补全结果若迟到仍会自动补上）: {title}")
                elif cover_mode == "ready" and not cover_is_usable(
                        cover, last_good_cover, last_album, album,
                        same_song=cover_same_song, same_id=cover_same_id,
                        allow_reuse=cover_from_enrichment):
                    # 同一首歌里封面突然变得不可用（例如 NP 中途清空/换成占位图），
                    # 也应当撤回，避免把无效图继续挂在卡片上。
                    cover_mode = "waiting"
                    cover_pending_since = now
                    print(f"[封面] 封面变为不可用，暂时撤下: {title}")

                need_update = (
                    current_mode != "PLAYING"
                    or song_changed
                    or cover_mode != prev_cover_mode
                    or lyric_state_changed
                    or abs(calc_start_ts - expected_start_ts) > 2
                )

                hover_text = album
                if SHOW_LYRIC_ON_HOVER and cached_lrc:
                    if smtc_pos_ms is not None:
                        # SMTC 的位置已外推到现在，毫秒级精度，直接用于匹配歌词行
                        pos_ms = smtc_pos_ms
                    else:
                        try:
                            prog_resp = requests.get(f"{BASE_URL}/api/query/progress", timeout=1).json()
                            pos_ms = int(prog_resp.get("progress", pos_sec * 1000))
                        except Exception:
                            pos_ms = pos_sec * 1000
                    lyric_line = get_current_lyric(cached_lrc, pos_ms)
                    if lyric_line:
                        hover_text = f"♪ {lyric_line}"
                elif SHOW_LYRIC_ON_HOVER and not cached_lrc and lyric_no_lyric \
                        and NO_LYRIC_HOVER_TEXT.strip():
                    # 仅在“确认无歌词”（纯音乐/三源均无）时显示固定文案；
                    # 歌词尚在加载时保持显示专辑名，避免短暂误报“纯音乐，请欣赏”
                    hover_text = NO_LYRIC_HOVER_TEXT.strip()

                if need_update or (SHOW_LYRIC_ON_HOVER and cached_lrc):
                    payload = {
                        "details": clamp_field(title, "未知歌曲"),
                        "state": clamp_field(author, "未知歌手"),
                        **extra_kwargs,
                    }
                    # 封面未就绪/已回退时不下发 large_image，避免 Discord 继续沿用上一首的封面
                    if cover_mode == "ready":
                        payload["large_image"] = cover
                    elif FALLBACK_COVER_ASSET:
                        payload["large_image"] = FALLBACK_COVER_ASSET
                    if hover_text:
                        payload["large_text"] = hover_text[:128]
                    # 仅在播放中下发 start/end，由 Discord 渲染走动的进度条
                    if duration > 0:
                        payload["start"] = calc_start_ts
                        payload["end"] = calc_start_ts + duration

                    rpc_mgr.update(**payload)
                    last_card_payload = dict(payload)
                    lyric_state_changed = False

                    if cur_key != last_song_key or current_mode != "PLAYING":
                        print(f"[同步] 正在播放: {title} - {author}")

                    current_mode = "PLAYING"
                    last_song_id = song_id
                    last_song_key = cur_key
                    expected_start_ts = calc_start_ts

            # 4. 情况 B：播放器开着，但当前没在播放
            else:
                # 4.1 手动暂停：hasSong=True，保留完整卡片但冻结进度条
                if has_song:
                    if current_mode == "PLAYING":
                        # 防抖：刚从播放停下来，缓冲期内先不更新，避免检测抖动导致闪烁
                        if pause_since is None:
                            pause_since = time.time()
                        if time.time() - pause_since < SWITCH_GRACE_SEC:
                            time.sleep(0.8)
                            continue

                    paused_song_id = str(track.get("id", ""))
                    paused_key = song_key(title, track.get("author", ""))
                    paused_album = smtc_album or track.get("album", "")
                    # 暂停状态下也可能切歌（暂停时点下一首），歌曲变化时需重建冻结卡片
                    if current_mode != "PAUSED" or paused_key != last_song_key:
                        payload = {
                            "details": clamp_field(title, "未知歌曲"),
                            "state": clamp_field(track.get("author", ""), "未知歌手"),
                            **extra_kwargs,
                        }
                        # 仅使用已确认可用的封面，避免把上一首的残留封面带上卡片
                        # search 模式：不采用 Now Playing 的封面，只用自有源
                        if COVER_SOURCE_MODE == "search" and cover_provider is not None:
                            paused_cover = ""
                        else:
                            paused_cover = track.get("cover", "")
                        paused_same = (paused_key == last_good_key)
                        paused_same_id = bool(paused_song_id) and (paused_song_id == last_good_id)
                        paused_from_rich = False
                        # 专辑冲突：SMTC 与 NP 的专辑名互相矛盾 → NP 封面不可信
                        _np_album = track.get("album", "") or ""
                        paused_conflict = bool(smtc_album) and bool(_np_album) and                             _identity_norm(smtc_album) != _identity_norm(_np_album)
                        if paused_conflict or not cover_is_usable(
                                paused_cover, last_good_cover, last_album, paused_album,
                                same_song=paused_same, same_id=paused_same_id):
                            paused_cover = ""
                        if not paused_cover and cover_provider is not None:
                            # NP 封面不可用：看看多源补全有没有结果
                            try:
                                rec = cover_provider.cached_record(
                                    title, track.get("author", ""), platform)
                                if rec and rec.get("cover"):
                                    paused_cand = rec["cover"]
                                    if cover_is_usable(paused_cand, last_good_cover,
                                                       last_album, paused_album,
                                                       same_song=paused_same,
                                                       same_id=paused_same_id,
                                                       allow_reuse=True):
                                        paused_cover = paused_cand
                                        paused_from_rich = True
                                        if not paused_album and rec.get("album"):
                                            paused_album = rec["album"]
                                elif rec is None:
                                    cover_provider.request(
                                        title, track.get("author", ""), platform)
                            except Exception:
                                pass
                        if paused_cover:
                            payload["large_image"] = paused_cover
                        elif FALLBACK_COVER_ASSET:
                            payload["large_image"] = FALLBACK_COVER_ASSET
                        # 悬停文本：暂停标识 + 专辑名（暂停后歌词冻结，不再逐秒刷新）
                        hover_text = paused_album
                        if hover_text:
                            payload["large_text"] = f"⏸ {hover_text}"[:128]
                        # 注意：不传 start/end，进度条冻结、不再继续走动
                        rpc_mgr.update(**payload)
                        last_card_payload = dict(payload)
                        last_song_id = paused_song_id
                        last_song_key = paused_key
                        if paused_cover:
                            last_good_cover = paused_cover
                            last_good_key = paused_key
                            last_good_id = paused_song_id
                            last_album = paused_album
                        # 恢复播放时要按新歌重新校验封面，避免用错误的图
                        cover_eval_song = None
                        current_mode = "PAUSED"
                        print("[状态] 已暂停，保留当前歌曲卡片（进度条已冻结）")

                # 4.2 切歌空档：hasSong=False，保持上一首卡片，直到下一首开始
                else:
                    if current_mode in ("PLAYING", "PAUSED"):
                        # 防抖：缓冲期内当作检测抖动，继续保持当前卡片
                        if pause_since is None:
                            pause_since = time.time()
                        if time.time() - pause_since < SWITCH_GRACE_SEC:
                            time.sleep(0.8)
                            continue
                        # 确认进入真实空档：重发一次去掉 start/end 的上一首卡片，
                        # 让进度条精确冻结在当前位置，内容原样保留直到下一首开始
                        if gap_since is None:
                            gap_since = time.time()
                            if last_card_payload:
                                frozen = {k: v for k, v in last_card_payload.items()
                                          if k not in ("start", "end")}
                                rpc_mgr.update(**frozen)
                            current_mode = "GAP"
                            print("[状态] 切歌空档，保持上一首歌曲卡片（进度条已冻结）")

                    if current_mode == "GAP":
                        # 持续空档：仅检查兜底超时，卡片继续保留，等下一首 PLAYING 直接替换
                        if GAP_MAX_HOLD_SEC > 0 and gap_since and \
                                time.time() - gap_since > GAP_MAX_HOLD_SEC:
                            rpc_mgr.update(**extra_kwargs)
                            current_mode = "IDLE"
                            last_song_id = None
                            lyric_song_id = None
                            pos_history = []
                            gap_since = None
                            print("[状态] 空档超过保留时限，降级为仅显示播放器名称")
                    elif current_mode not in ("PLAYING", "PAUSED"):
                        # NONE / IDLE：播放器刚打开还没播过歌，只显示应用名
                        if current_mode != "IDLE":
                            rpc_mgr.update(**extra_kwargs)
                            current_mode = "IDLE"
                            last_song_id = None
                            lyric_song_id = None
                            pos_history = []
                            print("[状态] 播放器已打开（空闲/待机），仅显示播放器名称")

        except requests.exceptions.RequestException:
            if current_mode != "NONE":
                try:
                    rpc_mgr.clear()
                except Exception:
                    pass
                current_mode = "NONE"
                last_song_id = None
                lyric_song_id = None
                pos_history = []
                pause_since = None
                gap_since = None
            print("[等待] Now Playing 服务未响应，2秒后重试...")
        except Exception as e:
            print(f"[异常] {e}，尝试重新连接 Discord...")
            current_mode = "NONE"
            last_song_id = None
            lyric_song_id = None
            pos_history = []
            pause_since = None
            gap_since = None
            rpc_mgr.reconnect()

        time.sleep(1.2)


if __name__ == "__main__":
    main()
