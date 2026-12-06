# -*- coding: utf-8 -*-
"""从 Windows SMTC（系统媒体传输控件）读取播放位置、状态与元数据。

为什么需要它
------------
Now Playing 给出的 seekbarCurrentPosition 是它自己维护的计时器推算值，
拖动进度条、暂停恢复后会产生明显漂移（实测与真实位置相差 12-14 秒），
进而导致 Discord 进度条不准、按进度匹配的歌词也对不上。时长同样可能错
（实测 QQ 歌曲 NP 报 300s，SMTC 为 226.8s）。

SMTC 由播放器主动上报，是系统层面的真实数据，但不同播放器上报能力不同：

    平台        位置   时长   歌名/歌手  专辑   播放状态
    网易云      有     无     有         有     有
    QQ音乐      有     有     有         有     有
    酷狗        无     无     有         无     有

因此本模块不采用“整个会话要么用要么不用”，而是把字段拆开：
能拿到什么就提供什么，调用方按字段逐项择优、缺失的部分回退 Now Playing。

设计要点
--------
- winrt 系列包为可选依赖：未安装时 available 为 False，调用方自动回退。
- 多会话环境（网易云 + 浏览器 + 残留播放器）下，先按平台进程名筛选，
  再用歌名相似度校验，避免读到别的播放器或上一首的残留会话。
- 位置外推：SMTC 的 position 对应 last_updated_time 那一刻，播放中需加上
  到今天的时间差；暂停时位置本身就冻结，不做外推。
- “无时间轴”守卫：酷狗等播放器只上报播放状态、位置恒为 0。必须区分
  “真的在 0 秒”和“根本不上报时间轴”，否则进度条会永远停在开头。
  判定方式：记录每个进程见过的最大位置，从未见过 >0 即视为不上报。
- 任何异常都吞掉并返回 None，绝不影响主程序。
"""

import threading
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher

try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as _SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as _PlaybackStatus,
    )
    WINRT_AVAILABLE = True
    WINRT_IMPORT_ERROR = ""
except Exception as _e:  # 允许未安装 winrt 时正常导入本模块
    _SessionManager = None
    _PlaybackStatus = None
    WINRT_AVAILABLE = False
    WINRT_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"


# 平台标识（Now Playing 的 platform）-> 可能的 SMTC 进程名（小写）
PLATFORM_PROCESS_NAMES = {
    "netease": ("cloudmusic.exe",),
    "qq": ("qqmusic.exe",),
    "kugou": ("kugou.exe", "kgmusic.exe"),
    "kuwo": ("kwmusic.exe", "kuwomusic.exe", "kwmusicclient.exe"),
    "soda": ("sodamusic.exe", "soda.exe"),
    "wesing": ("wesing.exe", "wesingpc.exe"),
    "spotify": ("spotify.exe",),
    "apple": ("applemusic.exe", "music.exe"),
    "youtube": ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"),
    "potplayer": ("potplayermini64.exe", "potplayermini.exe", "potplayer.exe"),
    "foobar": ("foobar2000.exe",),
    "aimp": ("aimp.exe",),
    "lx": ("lx-music-desktop.exe",),
    "yesplay": ("yesplaymusic.exe",),
    "cider": ("cider.exe",),
    "splayer-next": ("splayer-next.exe", "splayer.exe"),
    "miebo": ("miebo.exe",),
    "bq": ("bq.exe",),
    "huahua": ("huahua.exe",),
    "musicfree": ("musicfree.exe",),
    "salt": ("salt player.exe", "saltplayer.exe"),
    "browser": ("chrome.exe", "msedge.exe", "firefox.exe"),
}


def _norm(text) -> str:
    if text is None:
        return ""
    return str(text).strip().lower()


def _similarity(a, b) -> int:
    """0-100 的简单相似度，用于校验 SMTC 会话是否就是当前这首歌。"""
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return 0
    if x == y:
        return 100
    if x in y or y in x:
        short, long_ = (x, y) if len(x) <= len(y) else (y, x)
        return 70 + int(len(short) * 30 / len(long_))
    return int(round(SequenceMatcher(None, x, y).ratio() * 100))


class SmtcState:
    """某一时刻 SMTC 会话的播放状态快照。

    各字段可能是 None，表示该播放器没有提供这一项：
      - position=None  → 不上报时间轴（如酷狗），或数据过期
      - duration=None  → 不上报总时长（如网易云）
      - album=""       → 没有专辑名
    调用方按字段各自回退，不要假定字段齐全。
    """

    __slots__ = ("position", "duration", "playing", "paused", "stale",
                 "has_timeline", "title", "artist", "album", "app", "age")

    def __init__(self, position, duration, playing, paused, stale,
                 title, artist, album, app, age, has_timeline=True):
        self.position = position      # 秒（已外推到“现在”）；None 表示不可用
        self.duration = duration      # 秒；None 表示不可用
        self.playing = playing
        self.paused = paused
        self.stale = stale            # True 表示位置已过期、不宜采信
        self.has_timeline = has_timeline  # False 表示该会话不上报位置
        self.title = title
        self.artist = artist
        self.album = album
        self.app = app
        self.age = age                # 距 SMTC 上次更新的秒数

    def __repr__(self):
        pos = "无" if self.position is None else f"{self.position:.2f}s"
        return (f"<Smtc {self.app} pos={pos} dur={self.duration} "
                f"{'playing' if self.playing else 'paused'} "
                f"timeline={self.has_timeline} stale={self.stale}>")


class SmtcReader:
    """读取并匹配 SMTC 会话。所有方法都保证不抛异常。"""

    def __init__(self, refresh_sec=5.0, title_min_score=70, max_extrapolate_sec=5.0):
        self.refresh_sec = max(1.0, float(refresh_sec))
        self.title_min_score = int(title_min_score)
        self.max_extrapolate_sec = max(0.0, float(max_extrapolate_sec))
        self._manager = None
        self._sessions = []
        self._last_refresh = 0.0
        self._lock = threading.RLock()
        # 每个进程见过的最大位置，用于判断它是否真的上报时间轴
        self._max_seen = {}

    @property
    def available(self) -> bool:
        return WINRT_AVAILABLE

    # ---------- 内部 ----------
    def _ensure_manager(self):
        if self._manager is None:
            self._manager = _SessionManager.request_async().get()
            self._last_refresh = 0.0
        if time.time() - self._last_refresh >= self.refresh_sec or not self._sessions:
            try:
                self._sessions = list(self._manager.get_sessions())
            except Exception:
                self._sessions = []
            self._last_refresh = time.time()

    @staticmethod
    def _elapsed(last_updated):
        """距 SMTC 上次更新过了多少秒。last_updated 通常是带 UTC 时区的 datetime。"""
        if last_updated is None:
            return None
        try:
            now = datetime.now(timezone.utc)
            lu = last_updated
            if getattr(lu, "tzinfo", None) is None:
                lu = lu.replace(tzinfo=timezone.utc)
            return (now - lu).total_seconds()
        except Exception:
            return None

    def _read_session(self, session):
        """把一个 winrt 会话转成 SmtcState；完全不可用时返回 None。"""
        try:
            info = session.get_playback_info()
            timeline = session.get_timeline_properties()
        except Exception:
            return None

        status = info.playback_status
        playing = (status == _PlaybackStatus.PLAYING)
        paused = (status == _PlaybackStatus.PAUSED)
        if not playing and not paused:
            # CLOSED / STOPPED / CHANGING 等状态不提供可信位置
            return None

        raw_pos = timeline.position.total_seconds() if timeline.position is not None else None
        dur = timeline.end_time.total_seconds() if timeline.end_time is not None else None
        if dur is not None and dur <= 0:
            dur = None

        app = (session.source_app_user_model_id or "").lower()

        # ---- 是否真的上报时间轴：只有见过 >0 的位置才算 ----
        if raw_pos is not None and raw_pos > 0:
            prev = self._max_seen.get(app, 0.0)
            if raw_pos > prev:
                self._max_seen[app] = raw_pos
        has_timeline = self._max_seen.get(app, 0.0) > 0 or (dur is not None and dur > 0)
        if not has_timeline:
            # 酷狗这类只报状态的播放器：位置恒为 0，不能当作“播放到 0 秒”
            raw_pos = None

        age = self._elapsed(timeline.last_updated_time)
        stale = False
        if raw_pos is not None and playing:
            if age is None:
                stale = True
            elif age <= self.max_extrapolate_sec:
                raw_pos += age          # 外推到现在
            else:
                # 播放中却长时间未更新，说明 SMTC 停了，位置不可信
                stale = True
        # 暂停时不做外推：SMTC 的 position 就是暂停点

        try:
            props = session.try_get_media_properties_async().get()
            title = props.title or ""
            artist = props.artist or ""
            album = props.album_title or ""
        except Exception:
            title = artist = album = ""

        if raw_pos is not None and dur is not None and raw_pos > dur + 5:
            # 位置超出时长太多，说明数据异常
            raw_pos = None

        return SmtcState(raw_pos, dur, playing, paused, stale,
                         title, artist, album, app, age, has_timeline)

    def _collect(self, states):
        """丢弃完全不可用的状态，保留仍有信息价值的。"""
        out = []
        for st in states:
            if st is None:
                continue
            if st.position is not None and st.position < 0:
                continue
            out.append(st)
        return out

    # ---------- 对外 ----------
    def get_state(self, platform, title, artist=""):
        """返回与 (platform, title) 匹配的 SmtcState，匹配不到返回 None。

        返回的状态可能没有 position（播放器不上报时间轴），调用方应逐字段判断。
        """
        if not WINRT_AVAILABLE:
            return None
        with self._lock:
            try:
                self._ensure_manager()
                return self._match(platform, title, artist)
            except Exception:
                return None

    def _match(self, platform, title, artist):
        expected = PLATFORM_PROCESS_NAMES.get(_norm(platform), ())
        by_process = []
        if expected:
            for s in self._sessions:
                app = (s.source_app_user_model_id or "").lower()
                if app in expected:
                    by_process.append(s)

        if by_process:
            # 该平台的会话存在：必须通过歌名校验，避免拿到上一首的残留
            states = self._collect([self._read_session(s) for s in by_process])
            hits = [st for st in states
                    if _similarity(title, st.title) >= self.title_min_score]
            if not hits:
                return None     # 会话在但不是这首歌 → 宁可不采信
            # 播放中，或位置已推进过的暂停会话才可信；
            # 暂停且从未上报时间轴的会话多半是播放器残留的历史记录。
            usable = [st for st in hits
                      if st.playing or (st.position is not None and st.position > 0)]
            if not usable:
                return None
            usable.sort(key=lambda x: (_similarity(title, x.title),
                                       x.position is not None), reverse=True)
            return usable[0]

        # 平台进程名对不上（或平台未知）：退化为全局按歌名匹配
        if not title:
            return None
        states = self._collect([self._read_session(s) for s in self._sessions])
        hits = [st for st in states
                if _similarity(title, st.title) >= self.title_min_score]
        if not hits:
            return None
        # 优先正在播放的会话；其次是位置已推进过的暂停会话。
        # 位置为 0 且从未上报时间轴的暂停会话多半是残留，不采信。
        usable = [st for st in hits if st.playing or (st.position is not None and st.position > 0)]
        if not usable:
            return None
        usable.sort(key=lambda x: (x.playing, x.position is not None,
                                   _similarity(title, x.title)), reverse=True)
        return usable[0]

    def list_sessions(self):
        """诊断用：列出当前所有 SMTC 会话快照。"""
        if not WINRT_AVAILABLE:
            return []
        with self._lock:
            try:
                self._ensure_manager()
                return self._collect([self._read_session(s) for s in self._sessions])
            except Exception:
                return []
