# -*- coding: utf-8 -*-
"""
独立歌词提供器：不再依赖 Now Playing 的 /api/lyric，由本模块直接向
网易云音乐、QQ 音乐、LRCLIB 请求歌词，避免上游切歌时 id/专辑/时长错位
导致“曲对词不对”。

设计要点
--------
- 只信任调用方传入的 title / artist 作为搜索关键词，绝不沿用 Now Playing
  给出的 track id（该 id 在切歌瞬间可能仍指向上一首歌）。
- 搜索结果经过相似度评分后才采用，宁可不显示歌词也不硬选。
- 所有网络请求在独立工作线程串行执行，主循环永不阻塞。
- 内存 + 磁盘两级缓存；“无歌词”同样做负面缓存，避免反复请求。
- 网易云 EAPI 签名移植自上游 EapiHelper（原作者 WXRIW，Apache-2.0；
  Widdit 修改，MIT），仅使用 AES/ECB/PKCS5Padding 与 MD5，无登录态。

许可证归属保留见本文件末尾 NOTICE。
"""

import hashlib
import json
import os
import queue
import re
import threading
import time
from difflib import SequenceMatcher

import requests

try:  # 网易云 EAPI 签名依赖
    from Crypto.Cipher import AES
except ImportError:  # 允许在未安装 pycryptodome 时导入本模块，运行时再报错
    AES = None


# ==================== 常量 ====================

EAPI_KEY = b"e82ckenh8dichen8"
EAPI_UA = ("Mozilla/5.0 (Linux; Android 9; PCT-AL10) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/70.0.3538.64 HuaweiBrowser/10.0.3.311 Mobile Safari/537.36")
QQ_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
LRCLIB_UA = "now-playing-discord-rpc/1.0 (https://github.com/FWshaozi/now-playing-discord-rpc)"

EXACT_MATCH_THRESHOLD = 85       # 精确匹配阈值，与上游保持一致
SIGNIFICANT_KEYWORDS = (
    "remix", "live", "acoustic", "instrumental", "cover", "edit", "mix", "dj",
    "radio", "extended", "remaster", "remastered", "unplugged", "demo", "mashup",
    "现场", "翻唱", "伴奏", "钢琴版", "吉他版", "改编", "翻自", "重制", "混音",
    "慢速", "快速", "加速", "倍速", "粤语版", "填词",
)
# 纯音乐/无歌词的内容特征（网易云 JSON 行歌词里只有制作信息时使用）
LYRIC_BODY_MIN_LINES = 4         # 去掉制作信息后少于该行数视为无实际歌词
META_LINE_RE = re.compile(r"^(作词|作曲|编曲|制作人|出品|发行|监制|和声|混音|母带|吉他|贝斯|鼓|键盘|弦乐|录音|OP|SP|ISRC|语种|流派|专辑|歌手)\s*[:：]")


# ==================== 文本归一化与评分 ====================

def _full_to_half(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif ch == "\u3000":
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def normalize_text(text) -> str:
    """归一化：小写、全角转半角、括号统一、空白折叠。不做繁简转换（避免新依赖）。"""
    if text is None:
        return ""
    s = str(text).lower()
    for a, b in (("（", "("), ("）", ")"), ("[", "("), ("]", ")"),
                 ("【", "("), ("】", ")"), ("「", "("), ("」", ")"),
                 ("『", "("), ("』", ")"), ("〔", "("), ("〕", ")"),
                 ("〈", "("), ("〉", ")")):
        s = s.replace(a, b)
    s = _full_to_half(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _string_similarity(a: str, b: str) -> int:
    if not a or not b:
        return 0
    if a == b:
        return 100
    if a in b:
        return 70 + int(len(a) * 100 / len(b)) * 30 // 100
    if b in a:
        return 70 + int(len(b) * 100 / len(a)) * 30 // 100
    ratio = SequenceMatcher(None, a, b).ratio()
    return int(round(ratio * 100))


def _extract_base_title(title: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*", " ", title).strip()


def _extract_extras(title: str):
    return [m.group(1).strip().lower() for m in re.finditer(r"\(([^)]+)\)", title) if m.group(1).strip()]


def _title_score(local: str, cloud: str) -> int:
    if local == cloud:
        return 100
    lb, cb = _extract_base_title(local), _extract_base_title(cloud)
    base = _string_similarity(lb, cb)
    if base < 70:
        return base // 4
    if base < 85:
        return base // 3
    if base < 95:
        return base // 2
    score = 100 - (100 - base)
    # 版本词惩罚：本地带 Live/Remix 等而云端不带，重罚
    local_kw = {k for k in SIGNIFICANT_KEYWORDS if any(k in e for e in _extract_extras(local))}
    cloud_kw = {k for k in SIGNIFICANT_KEYWORDS if any(k in e for e in _extract_extras(cloud))}
    if local_kw and not cloud_kw:
        score -= 55
    elif cloud_kw and not local_kw:
        score -= 45
    elif local_kw and cloud_kw and local_kw != cloud_kw:
        score -= 40
    return max(0, score)


def _split_artists(artist: str):
    if not artist:
        return []
    parts = re.split(r"[/／&,，、]", artist)
    return [_extract_base_title(normalize_text(p)) for p in (x.strip() for x in parts) if p.strip()]


def _artist_score(local: str, cloud: str) -> int:
    la, ca = _split_artists(local), _split_artists(cloud)
    if not la and not ca:
        return 100
    if not la or not ca:
        return 50
    matched = sum(1 for x in la if any(_string_similarity(x, y) >= 80 for y in ca))
    if matched == 0:
        return 0
    if len(la) == 1 and matched == 1:
        return 100
    local_ratio = matched / len(la)
    cloud_ratio = matched / len(ca)
    return max(55, int(local_ratio * 70 + cloud_ratio * 30))


def calculate_similarity(local_title, local_artist, cloud_title, cloud_artist) -> int:
    """简化版上游 SongMatchingUtil：标题 65% + 歌手 35%。返回 0-100。"""
    lt, ct = normalize_text(local_title), normalize_text(cloud_title)
    if not lt or not ct:
        return 0
    ts = _title_score(lt, ct)
    if ts < 30:
        return ts
    la, ca = normalize_text(local_artist), normalize_text(cloud_artist)
    arts = _artist_score(la, ca)
    if arts == 0 and la and ca:
        return min(ts // 2, 40)
    return max(0, min(100, int(ts * 0.65 + arts * 0.35)))


def split_window_title(window_title: str):
    """对应上游 SongUtil.parseWindowTitle，按最后一个 ' - ' 拆分歌名/歌手。"""
    if not window_title:
        return "", ""
    pivot = " - "
    if pivot in window_title:
        pos = window_title.rfind(pivot)
        return window_title[:pos].strip(), window_title[pos + len(pivot):].strip()
    return window_title.strip(), ""


# ==================== 歌词文本规整 ====================

def _line_is_json_lyric(line: str) -> bool:
    """判断单行是否为网易云新版 JSON 行歌词。

    注意：网易云返回的 lrc 经常是“混合格式”——制作信息行是 JSON
    （{"t":0,"c":[{"tx":"作词: "}...]}），正文却是标准 LRC（[00:09.06]...）。
    因此必须逐行判断，不能只看第一行，否则正文会被整段丢弃。
    """
    s = line.strip()
    return s.startswith("{") and '"t"' in s and '"c"' in s


def json_lines_to_lrc(text: str) -> str:
    """逐行把网易云 JSON 行歌词转成标准 LRC；非 JSON 行原样保留。"""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if not _line_is_json_lyric(line):
            # 已经是标准 LRC 或纯文本，保留原样
            out.append(line)
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        t_ms = int(obj.get("t", 0))
        words = "".join(seg.get("tx", "") for seg in obj.get("c", []) if isinstance(seg, dict))
        words = words.strip()
        if not words:
            continue
        mm = t_ms // 60000
        ss = (t_ms % 60000) // 1000
        cs = (t_ms % 1000) // 10
        out.append(f"[{mm:02d}:{ss:02d}.{cs:02d}]{words}")
    return "\n".join(out)


def has_real_lyric(lrc_text: str) -> bool:
    """剔除制作信息行后，判断是否存在真正的歌词正文。"""
    if not lrc_text:
        return False
    body = []
    for line in lrc_text.splitlines():
        content = re.sub(r"^\[[0-9:.]+\]", "", line).strip()
        if not content:
            continue
        if META_LINE_RE.match(content):
            continue
        body.append(content)
    return len(body) >= LYRIC_BODY_MIN_LINES


def normalize_lyric_text(raw: str):
    """统一把上游返回规整为标准 LRC；返回 (lrc 或 None, is_instrumental)。"""
    if not raw or not raw.strip():
        return None, True
    text = raw.strip()
    # 逐行检测：只要存在 JSON 行就做转换，混合格式也能正确处理
    if any(_line_is_json_lyric(ln) for ln in text.splitlines() if ln.strip()):
        text = json_lines_to_lrc(text)
    if not text:
        return None, True
    if "纯音乐，请欣赏" in text or not has_real_lyric(text):
        return None, True
    return text, False


# ==================== 网易云 EAPI ====================

def _eapi_encrypt(url: str, data: dict) -> dict:
    if AES is None:
        raise RuntimeError("缺少 pycryptodome 依赖，无法调用网易云 EAPI（pip install pycryptodome）")
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    path = url.replace("https://interface3.music.163.com/e", "/").replace(
        "https://interface.music.163.com/e", "/")
    digest = hashlib.md5(("nobody" + path + "use" + text + "md5forencrypt").encode("utf-8")).hexdigest()
    payload = path + "-36cd479b6b5-" + text + "-36cd479b6b5-" + digest
    raw = payload.encode("utf-8")
    pad = 16 - len(raw) % 16
    cipher = AES.new(EAPI_KEY, AES.MODE_ECB)
    encrypted = cipher.encrypt(raw + bytes([pad]) * pad)
    return {"params": encrypted.hex().upper()}


def _eapi_post(url: str, data: dict, timeout):
    header = {"os": "android", "appver": "8.0.0", "versioncode": "140",
              "__csrf": "", "buildver": str(int(time.time())), "channel": "",
              "deviceId": "", "mobilename": "", "resolution": "1920x1080",
              "osver": "", "MUSIC_U": ""}
    payload = dict(data)
    payload["header"] = json.dumps(header, separators=(",", ":"))
    cookie = "; ".join(f"{k}={v}" for k, v in header.items())
    resp = requests.post(url, data=_eapi_encrypt(url, payload),
                         headers={"User-Agent": EAPI_UA, "Referer": "https://music.163.com/",
                                  "Cookie": cookie}, timeout=timeout)
    return resp.json()


# ==================== 数据源 ====================

class LyricCandidate:
    __slots__ = ("source", "song_id", "title", "artist", "duration", "score")

    def __init__(self, source, song_id, title, artist, duration, score=0):
        self.source = source
        self.song_id = song_id
        self.title = title
        self.artist = artist
        self.duration = duration
        self.score = score

    def __repr__(self):
        return f"<{self.source} {self.score}分 {self.title} - {self.artist} id={self.song_id}>"


class BaseSource:
    name = "base"

    def __init__(self, timeout):
        self.timeout = timeout

    def search(self, title, artist):
        raise NotImplementedError

    def fetch_lrc(self, candidate: LyricCandidate):
        """返回 (lrc:str|None, instrumental:bool)"""
        raise NotImplementedError


class NeteaseSource(BaseSource):
    name = "netease"

    def search(self, title, artist):
        keyword = f"{title} - {artist}" if artist else title
        # 上游规则：周杰伦在网易云无版权，直接返回空让调度器走 QQ
        if "周杰伦" in (artist or "") or "周杰倫" in (artist or ""):
            return []
        j = _eapi_post("https://interface3.music.163.com/eapi/search/get",
                       {"s": keyword, "limit": "8", "offset": "0", "type": "1", "csrf_token": ""},
                       self.timeout)
        if j.get("code") != 200:
            raise RuntimeError(f"网易云搜索响应码异常: {j.get('code')}")
        songs = (j.get("result") or {}).get("songs") or []
        out = []
        for s in songs[:8]:
            artists = " / ".join(a.get("name", "") for a in s.get("artists", []))
            out.append(LyricCandidate(
                self.name, str(s.get("id")), s.get("name", ""), artists,
                int(s.get("duration", 0)) // 1000))
        return out

    def fetch_lrc(self, candidate):
        j = _eapi_post("https://interface3.music.163.com/eapi/song/lyric/v1",
                       {"id": candidate.song_id, "cp": "false", "lv": "0", "kv": "0",
                        "tv": "0", "rv": "0", "yv": "0", "ytv": "0", "yrv": "0",
                        "csrf_token": ""}, self.timeout)
        if j.get("code") != 200:
            raise RuntimeError(f"网易云歌词响应码异常: {j.get('code')}")
        raw = (j.get("lrc") or {}).get("lyric")
        return normalize_lyric_text(raw or "")


class QQSource(BaseSource):
    name = "qq"

    def _search_new(self, keyword):
        body = {"comm": {"ct": 24, "cv": 0, "uin": "0"},
                "req_1": {"method": "DoSearchForQQMusicDesktop",
                          "module": "music.search.SearchCgiService",
                          "param": {"search_type": 0, "query": keyword,
                                    "page_num": 1, "num_per_page": 8}}}
        resp = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                             headers={"User-Agent": QQ_UA, "Referer": "https://y.qq.com/"},
                             timeout=self.timeout)
        j = resp.json()
        data = ((j.get("req_1") or {}).get("data") or {})
        lst = (((data.get("body") or {}).get("song") or {}).get("list")) or []
        out = []
        for s in lst:
            album = s.get("album") or {}
            out.append((s.get("mid") or s.get("id") or "",
                        s.get("title") or s.get("name") or "",
                        " / ".join(x.get("name", "") for x in (s.get("singer") or [])),
                        s.get("interval") or 0))
        return out

    def _search_old(self, keyword):
        params = {"ct": "24", "qqmusic_ver": "1298", "remoteplace": "txt.yqq.center",
                  "t": "0", "aggr": "1", "cr": "1", "catZhida": "1", "lossless": "0",
                  "flag_qc": "0", "p": "1", "n": "8", "w": keyword, "g_tk": "5381",
                  "loginUin": "0", "hostUin": "0", "format": "json", "inCharset": "utf8",
                  "outCharset": "utf8", "notice": "0", "platform": "yqq", "needNewCode": "0"}
        resp = requests.get("https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                            params=params, headers={"User-Agent": QQ_UA,
                                                    "Referer": "https://y.qq.com/"},
                            timeout=self.timeout)
        j = resp.json()
        lst = (((j.get("data") or {}).get("song") or {}).get("list")) or []
        out = []
        for s in lst:
            out.append((str(s.get("songid")), s.get("songname", ""),
                        " / ".join(x.get("name", "") for x in (s.get("singer") or [])),
                        s.get("interval") or 0))
        return out

    def _search_smartbox(self, keyword):
        params = {"key": keyword, "format": "json", "inCharset": "utf8",
                  "outCharset": "utf-8", "g_tk": "5381"}
        resp = requests.get("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
                            params=params, headers={"User-Agent": QQ_UA,
                                                    "Referer": "https://y.qq.com/"},
                            timeout=self.timeout)
        j = resp.json()
        items = (((j.get("data") or {}).get("song") or {}).get("itemlist")) or []
        out = []
        for s in items:
            out.append((str(s.get("id") or ""), s.get("name", ""),
                        s.get("singer", ""), 0))
        return out

    def search(self, title, artist):
        """三级兜底：新接口 → 旧接口 → smartbox。

        任一接口拿到结果即返回；全部失败才抛出，让上层区分“网络故障”
        （不写负面缓存、稍后重试）与“确实没有这首歌”。
        """
        keyword = f"{title} - {artist}" if artist else title
        last_err = None
        any_ok = False          # 是否至少有一个接口正常响应过（哪怕结果为空）
        for fn in (self._search_new, self._search_old, self._search_smartbox):
            try:
                rows = fn(keyword)
            except Exception as e:
                last_err = e
                continue
            any_ok = True
            if rows:
                out = []
                for sid, name, singer, interval in rows[:8]:
                    if not sid:
                        continue
                    out.append(LyricCandidate(self.name, sid, name, singer,
                                              int(interval) if interval else 0))
                if out:
                    return out
        # 只有“所有接口都失败”才算网络故障；有接口正常返回空 = 确实搜不到
        if not any_ok and last_err is not None:
            raise RuntimeError(f"QQ 所有搜索接口均失败: {last_err}")
        return []

    def fetch_lrc(self, candidate):
        params = {"musicid": candidate.song_id, "callback": "MusicJsonCallback_lrc",
                  "pcachetime": str(int(time.time() * 1000)), "g_tk": "5381",
                  "jsonpCallback": "MusicJsonCallback_lrc", "loginUin": "0",
                  "hostUin": "0", "format": "json", "inCharset": "utf8", "outCharset": "utf8",
                  "notice": "0", "platform": "yqq", "needNewCode": "0", "nobase64": "1"}
        resp = requests.get("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                            params=params, headers={"User-Agent": QQ_UA,
                                                    "Referer": "https://y.qq.com/"},
                            timeout=self.timeout)
        text = resp.text.strip()
        if text.startswith("MusicJsonCallback_lrc("):
            text = text[len("MusicJsonCallback_lrc("):-1]
        j = json.loads(text)
        if j.get("retcode") == -1901 or j.get("code") == -1901:
            return None, True
        return normalize_lyric_text(j.get("lyric", "") or "")


class LrclibSource(BaseSource):
    """LRCLIB 作为第三兜底，冷门中文歌覆盖率有限，但主流歌曲可用，聊胜于无。"""
    name = "lrclib"

    def search(self, title, artist):
        params = {"track_name": title, "artist_name": artist}
        resp = requests.get("https://lrclib.net/api/search", params=params,
                            headers={"User-Agent": LRCLIB_UA}, timeout=self.timeout)
        if resp.status_code == 429:
            retry = int(resp.headers.get("Retry-After", "5") or "5")
            time.sleep(max(1, retry))
            return []
        if resp.status_code != 200:
            return []
        out = []
        for item in resp.json()[:8]:
            out.append(LyricCandidate(
                self.name, str(item.get("id")), item.get("trackName", ""),
                item.get("artistName", ""), int(item.get("duration") or 0)))
        return out

    def fetch_lrc(self, candidate):
        resp = requests.get(f"https://lrclib.net/api/get/{candidate.song_id}",
                            headers={"User-Agent": LRCLIB_UA}, timeout=self.timeout)
        if resp.status_code != 200:
            return None, True
        j = resp.json()
        if j.get("instrumental"):
            return None, True
        # 优先同步歌词，没有则放弃纯文本（无法按进度匹配）
        return normalize_lyric_text(j.get("syncedLyrics", "") or "")


# ==================== 调度与缓存 ====================

class LyricResult:
    __slots__ = ("sig", "lrc", "instrumental", "source", "ok", "error")

    def __init__(self, sig, lrc=None, instrumental=False, source="", ok=True, error=""):
        self.sig = sig
        self.lrc = lrc
        self.instrumental = instrumental
        self.source = source
        self.ok = ok
        self.error = error


class LyricProvider:
    """对外门面：request() 投递任务（非阻塞），poll() 取最新结果。"""

    def __init__(self, cache_dir, timeout=(3, 8), negative_ttl=1800,
                 fallback_to_nowplaying=True, disk_cache=True, retry_interval=20.0):
        self.timeout = timeout
        self.negative_ttl = negative_ttl
        self.fallback_to_nowplaying = fallback_to_nowplaying
        self.disk_cache = disk_cache
        self.retry_interval = retry_interval
        self.cache_dir = cache_dir
        if disk_cache:
            os.makedirs(cache_dir, exist_ok=True)
        self.netease = NeteaseSource(timeout)
        self.qq = QQSource(timeout)
        self.lrclib = LrclibSource(timeout)
        self._mem = {}                     # sig -> dict
        self._lock = threading.RLock()
        self._queue = queue.Queue(maxsize=4)
        self._latest = {}                 # sig -> LyricResult
        self._attempts = {}               # sig -> 上次投递时间，用于失败重试限速
        self._worker = threading.Thread(target=self._run, name="lyric-worker", daemon=True)
        self._worker.start()

    # ---- 签名与缓存 ----
    @staticmethod
    def make_sig(title, artist):
        return normalize_text(title) + "|" + normalize_text(artist)

    def _cache_path(self, sig):
        digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, digest + ".json")

    def _read_cache(self, sig):
        with self._lock:
            if sig in self._mem:
                rec = self._mem[sig]
                if rec.get("negative") and time.time() - rec["ts"] > self.negative_ttl:
                    return None
                return rec
        if not self.disk_cache:
            return None
        path = self._cache_path(sig)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                rec = json.load(f)
            if rec.get("negative") and time.time() - rec["ts"] > self.negative_ttl:
                return None
            with self._lock:
                self._mem[sig] = rec
            return rec
        except (OSError, ValueError):
            return None

    def _write_cache(self, sig, lrc, instrumental, source):
        rec = {"ts": time.time(), "lrc": lrc, "negative": not lrc,
               "instrumental": instrumental, "source": source}
        with self._lock:
            self._mem[sig] = rec
        if self.disk_cache:
            try:
                tmp = self._cache_path(sig) + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(rec, f, ensure_ascii=False)
                os.replace(tmp, self._cache_path(sig))
            except OSError:
                pass

    # ---- 对外接口 ----
    def request(self, title, artist):
        """非阻塞：请求某首歌的歌词，返回签名。

        可安全地反复调用（主循环每轮调用也没问题）：
          - 已有缓存（含负面缓存）→ 立即返回，不重复请求；
          - 上次尝试失败且未超过 retry_interval → 跳过，避免刷爆外部接口；
          - 否则投递任务。
        """
        sig = self.make_sig(title, artist)
        if self._read_cache(sig) is not None:
            return sig
        now = time.time()
        with self._lock:
            last = self._attempts.get(sig)
            if last is not None and now - last < self.retry_interval:
                return sig
            self._attempts[sig] = now
        try:
            self._queue.put_nowait((sig, title, artist))
        except queue.Full:
            # 队列满说明工作线程繁忙或网络大面积超时：丢弃一个旧任务只留最新需求
            try:
                self._queue.get_nowait()
                self._queue.put_nowait((sig, title, artist))
            except queue.Empty:
                pass
        return sig

    def poll(self, sig):
        """取已完成的结果；未完成或不存在返回 None。"""
        with self._lock:
            return self._latest.get(sig)

    def cached_lrc(self, title, artist):
        """同步读缓存（含磁盘），供调用方立即使用；无缓存返回 None。"""
        rec = self._read_cache(self.make_sig(title, artist))
        if not rec:
            return None
        return rec.get("lrc")

    def cached_record(self, title, artist):
        """同步读完整缓存记录（含 negative 标记），供调用方区分“加载中”与“确认无歌词”。

        返回 dict：
          {"lrc": 歌词或 None, "negative": True 表示已确认无可用歌词, "source": ...}
        尚未完成时返回 None。
        """
        return self._read_cache(self.make_sig(title, artist))

    # ---- 工作线程 ----
    def _run(self):
        while True:
            try:
                sig, title, artist = self._queue.get()
                # 合并队列中的重复请求
                drained = [sig]
                while True:
                    try:
                        s2, t2, a2 = self._queue.get_nowait()
                        drained.append(s2)
                        sig, title, artist = s2, t2, a2
                    except queue.Empty:
                        break
                if self._read_cache(sig) is not None:
                    continue
                result = self._resolve(sig, title, artist)
                with self._lock:
                    self._latest[sig] = result
            except Exception as e:  # 工作线程不能因任何异常退出
                with self._lock:
                    self._latest[sig] = LyricResult(sig, ok=False, error=str(e))

    def _pick_best(self, candidates, title, artist):
        best = None
        for c in candidates:
            c.score = calculate_similarity(title, artist, c.title, c.artist)
            if c.score >= EXACT_MATCH_THRESHOLD and (best is None or c.score > best.score):
                best = c
        return best

    def _try_source(self, source, title, artist):
        candidates = source.search(title, artist)
        best = self._pick_best(candidates, title, artist)
        if best is None:
            return None, False, f"{source.name} 无达标候选"
        lrc, instrumental = source.fetch_lrc(best)
        if lrc:
            return lrc, instrumental, source.name
        return None, instrumental, f"{source.name} 候选 {best.title} 无可用歌词"

    def _resolve(self, sig, title, artist) -> LyricResult:
        # 顺序：网易云 → QQ → LRCLIB；周杰伦因版权原因网易云内部直接返回空。
        errors = []
        had_error = False        # 是否有源因网络/解析异常失败（区别于“正常查无结果”）
        any_instrumental = False
        for source in (self.netease, self.qq, self.lrclib):
            try:
                lrc, instrumental, info = self._try_source(source, title, artist)
                if lrc:
                    self._write_cache(sig, lrc, False, source.name)
                    return LyricResult(sig, lrc=lrc, source=source.name)
                if instrumental:
                    any_instrumental = True
                errors.append(info)
            except Exception as e:
                had_error = True
                errors.append(f"{source.name} 异常: {e}")

        if had_error:
            # 有源因网络/解析问题失败，不能断定“没有歌词”：
            # 不写负面缓存，留待下次重试，否则一次网络抖动会让整首歌都没词。
            return LyricResult(sig, lrc=None, instrumental=any_instrumental,
                               source="", ok=False, error="; ".join(errors))

        # 所有源都正常响应但没有可用歌词：写入负面缓存，避免反复请求
        self._write_cache(sig, None, any_instrumental, "")
        return LyricResult(sig, lrc=None, instrumental=any_instrumental,
                           source="", error="; ".join(errors))


# NOTICE（许可证归属）
# EAPI 签名算法移植自 Widdit/now-playing-service 的 EapiHelper.java，
# 其原始来源为 WXRIW/Lyricify-Lyrics-Helper（Apache License 2.0），
# 由 Widdit 修改后以 MIT License 发布。本文件保留上述署名。
