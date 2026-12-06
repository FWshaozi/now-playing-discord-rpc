# -*- coding: utf-8 -*-
"""多源专辑封面补全。

背景
----
Now Playing 对部分平台/部分歌曲拿不到封面，会返回占位图
（spotify_no_cover.jpg）或空字符串。实测 QQ 音乐正在播放时 NP 返回的
album 为空、cover 是占位图，导致 Discord 卡片没有图片。

本模块在 NP 封面不可用时，自行到多个音乐平台检索同一首歌的封面，
按“歌名+歌手”相似度择优，并优先采用当前正在播放平台提供的封面。

支持的来源（均已实测可用）
--------------------------
- 网易云：搜索 → song/detail → album.picUrl（真实封面，已验证）
- QQ 音乐：搜索 → albummid → y.qq.com 封面模板
- 酷我：搜索 → web_albumpic_short → img2.kuwo.cn 封面（已验证）
- iTunes：搜索 → artworkUrl100 升清到 500x500bb（已验证）

设计要点
--------
- 异步：独立工作线程，主循环只投递任务和读结果，永不阻塞。
- 缓存：内存 + 磁盘，“确实没有封面”做负面缓存；网络异常不写负面缓存，
  避免一次抖动导致整首歌都没有封面。
- 择优：每个候选都要通过相似度门槛（默认 85 分）；当前平台来源额外加分，
  但仍允许其他平台在相关度明显更高时胜出。
- 任何异常都吞掉，返回 None 由调用方回退到“只显示应用图标”。
"""

import hashlib
import json
import os
import queue
import threading
import time

import requests

try:
    from lyric_provider import calculate_similarity, normalize_text
except Exception:  # 允许单独使用本模块
    def normalize_text(text):
        return "" if text is None else str(text).strip().lower()

    def calculate_similarity(lt, la, ct, ca):
        import difflib
        x, y = normalize_text(lt), normalize_text(ct)
        if not x or not y:
            return 0
        a, b = normalize_text(la), normalize_text(ca)
        s = int(round(difflib.SequenceMatcher(None, x, y).ratio() * 100))
        if a and b:
            s = int(s * 0.65 + int(round(difflib.SequenceMatcher(None, a, b).ratio() * 100)) * 0.35)
        return s

REQUEST_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

MIN_COVER_SCORE = 85      # 封面候选的最低相似度
PLATFORM_BONUS = 10       # 当前播放平台来源的加分
EARLY_ACCEPT_SCORE = 95   # 首选来源达到该分数即可不再比较其他来源


class CoverCandidate:
    __slots__ = ("source", "title", "artist", "album", "cover", "duration", "score")

    def __init__(self, source, title, artist, album, cover, duration=None, score=0):
        self.source = source
        self.title = title
        self.artist = artist
        self.album = album
        self.cover = cover
        self.duration = duration
        self.score = score

    def __repr__(self):
        return f"<{self.source} {self.score}分 {self.title} - {self.artist} {self.cover}>"


class _BaseSource:
    name = "base"
    supports_cover = True

    def __init__(self, timeout):
        self.timeout = timeout

    def best(self, title, artist):
        """返回该来源的最佳候选（CoverCandidate 或 None）。

        网络/解析异常应抛出，让调度器区分“失败”与“确实没有”。
        """
        raise NotImplementedError


# ==================== 网易云 ====================
class NeteaseCover(_BaseSource):
    name = "netease"

    def _eapi_post(self, url, data):
        # 复用 lyric_provider 的 EAPI 签名实现，避免重复维护加密逻辑
        from lyric_provider import _eapi_post
        return _eapi_post(url, data, self.timeout)

    def best(self, title, artist):
        keyword = f"{title} - {artist}" if artist else title
        j = self._eapi_post("https://interface3.music.163.com/eapi/search/get",
                            {"s": keyword, "limit": "8", "offset": "0",
                             "type": "1", "csrf_token": ""})
        songs = (j.get("result") or {}).get("songs") or []
        if not songs:
            return None
        scored = []
        for s in songs:
            ca = " / ".join(a.get("name", "") for a in (s.get("artists") or []))
            scored.append((calculate_similarity(title, artist, s.get("name", ""), ca), s))
        scored.sort(key=lambda x: x[0], reverse=True)
        score, song = scored[0]
        if score < MIN_COVER_SCORE:
            return None
        try:
            r = requests.get("https://music.163.com/api/song/detail/",
                             params={"ids": "[%s]" % song.get("id")},
                             headers={"User-Agent": REQUEST_UA,
                                      "Referer": "https://music.163.com/"},
                             timeout=self.timeout)
            detail = r.json()
        except Exception:
            raise
        songs2 = detail.get("songs") or []
        if not songs2:
            return None
        al = songs2[0].get("album") or {}
        cover = al.get("picUrl") or al.get("blurPicUrl")
        if not cover:
            return None
        dur = songs2[0].get("duration")
        return CoverCandidate(self.name, song.get("name", ""),
                              " / ".join(a.get("name", "") for a in (song.get("artists") or [])),
                              al.get("name") or "", cover,
                              int(dur) // 1000 if dur else None, score)


# ==================== QQ 音乐 ====================
class QQCover(_BaseSource):
    name = "qq"

    def _search_new(self, keyword):
        body = {"comm": {"ct": 24, "cv": 0, "uin": "0"},
                "req_1": {"method": "DoSearchForQQMusicDesktop",
                          "module": "music.search.SearchCgiService",
                          "param": {"search_type": 0, "query": keyword,
                                    "page_num": 1, "num_per_page": 8}}}
        r = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                          headers={"User-Agent": REQUEST_UA, "Referer": "https://y.qq.com/"},
                          timeout=self.timeout)
        j = r.json()
        data = ((j.get("req_1") or {}).get("data") or {})
        lst = (((data.get("body") or {}).get("song") or {}).get("list")) or []
        out = []
        for s in lst:
            album = s.get("album") or {}
            out.append({"title": s.get("title") or s.get("name") or "",
                        "artist": " / ".join(x.get("name", "") for x in (s.get("singer") or [])),
                        "album": album.get("name") or "",
                        "albummid": album.get("mid") or s.get("albummid") or "",
                        "duration": s.get("interval")})
        return out

    def _search_old(self, keyword):
        params = {"ct": "24", "qqmusic_ver": "1298", "remoteplace": "txt.yqq.center",
                  "t": "0", "aggr": "1", "cr": "1", "catZhida": "1", "lossless": "0",
                  "flag_qc": "0", "p": "1", "n": "8", "w": keyword, "g_tk": "5381",
                  "loginUin": "0", "hostUin": "0", "format": "json", "inCharset": "utf8",
                  "outCharset": "utf8", "notice": "0", "platform": "yqq", "needNewCode": "0"}
        r = requests.get("https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                         params=params,
                         headers={"User-Agent": REQUEST_UA, "Referer": "https://y.qq.com/"},
                         timeout=self.timeout)
        j = r.json()
        lst = (((j.get("data") or {}).get("song") or {}).get("list")) or []
        out = []
        for s in lst:
            out.append({"title": s.get("songname", ""),
                        "artist": " / ".join(x.get("name", "") for x in (s.get("singer") or [])),
                        "album": s.get("albumname", "") or "",
                        "albummid": s.get("albummid", "") or "",
                        "duration": s.get("interval")})
        return out

    def _search_smartbox(self, keyword):
        params = {"key": keyword, "format": "json", "inCharset": "utf8",
                  "outCharset": "utf-8", "g_tk": "5381"}
        r = requests.get("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
                         params=params,
                         headers={"User-Agent": REQUEST_UA, "Referer": "https://y.qq.com/"},
                         timeout=self.timeout)
        j = r.json()
        items = (((j.get("data") or {}).get("song") or {}).get("itemlist")) or []
        out = []
        for s in items:
            out.append({"title": s.get("name", ""), "artist": s.get("singer", ""),
                        "album": "", "albummid": s.get("albummid", "") or "",
                        "duration": None})
        return out

    def search(self, title, artist):
        """三级兜底：新接口 → 旧接口 → smartbox。

        每个接口失败（异常/非 JSON）时继续尝试下一个；全部失败则抛出，
        以便上层区分“网络故障”与“确实没有结果”。
        """
        keyword = f"{title} - {artist}" if artist else title
        last_err = None
        any_ok = False
        for fn in (self._search_new, self._search_old, self._search_smartbox):
            try:
                got = fn(keyword)
            except Exception as e:
                last_err = e
                continue
            any_ok = True
            if got:
                return got
        if not any_ok and last_err is not None:
            raise RuntimeError(f"QQ 所有搜索接口均失败: {last_err}")
        return []

    def best(self, title, artist):
        items = self.search(title, artist)
        if not items:
            return None
        scored = []
        for s in items:
            if not s.get("albummid"):
                continue
            scored.append((calculate_similarity(title, artist, s["title"], s["artist"]), s))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)
        score, s = scored[0]
        if score < MIN_COVER_SCORE:
            return None
        cover = f"https://y.qq.com/music/photo_new/T002R500x500M000{s['albummid']}_1.jpg"
        return CoverCandidate(self.name, s["title"], s["artist"], s["album"], cover,
                              s.get("duration"), score)


# ==================== 酷我 ====================
class KuwoCover(_BaseSource):
    name = "kuwo"

    def best(self, title, artist):
        keyword = f"{title} {artist}" if artist else title
        params = {"all": keyword, "vipver": "1", "client": "kt", "ft": "music",
                  "cluster": "0", "strategy": "2012", "encoding": "utf8",
                  "rformat": "json", "mobi": "1", "issubtitle": "1",
                  "pn": "0", "rn": "8"}
        r = requests.get("https://www.kuwo.cn/search/searchMusicBykeyWord",
                         params=params,
                         headers={"User-Agent": REQUEST_UA, "Referer": "https://www.kuwo.cn/",
                                  "csrf": ""}, timeout=self.timeout)
        j = r.json()
        items = j.get("abslist") or []
        scored = []
        for s in items:
            pic = s.get("web_albumpic_short")
            if not pic:
                continue
            scored.append((calculate_similarity(title, artist, s.get("NAME", ""), s.get("ARTIST", "")), s))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)
        score, s = scored[0]
        if score < MIN_COVER_SCORE:
            return None
        cover = "https://img2.kuwo.cn/star/albumcover/" + s["web_albumpic_short"]
        dur = s.get("DURATION")
        return CoverCandidate(self.name, s.get("NAME", ""), s.get("ARTIST", ""),
                              s.get("ALBUM", "") or "", cover,
                              int(dur) if dur and str(dur).isdigit() else None, score)


# ==================== iTunes ====================
class ItunesCover(_BaseSource):
    name = "itunes"

    def best(self, title, artist):
        term = f"{title} {artist}" if artist else title
        r = requests.get("https://itunes.apple.com/search",
                         params={"term": term, "entity": "song", "limit": "8"},
                         headers={"User-Agent": REQUEST_UA}, timeout=self.timeout)
        j = r.json()
        items = j.get("results") or []
        scored = []
        for it in items:
            art = it.get("artworkUrl100")
            if not art:
                continue
            scored.append((calculate_similarity(title, artist,
                                                it.get("trackName", ""),
                                                it.get("artistName", "")), it))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0], reverse=True)
        score, it = scored[0]
        if score < MIN_COVER_SCORE:
            return None
        cover = art.replace("100x100bb", "500x500bb")
        dur = it.get("trackTimeMillis")
        return CoverCandidate(self.name, it.get("trackName", ""), it.get("artistName", ""),
                              it.get("collectionName", "") or "", cover,
                              int(dur) // 1000 if dur else None, score)


# 平台标识 -> 优先使用的封面来源
PLATFORM_PREFERRED_SOURCE = {
    "netease": "netease",
    "qq": "qq",
    "kuwo": "kuwo",
}


class CoverResult:
    __slots__ = ("sig", "cover", "album", "duration", "source", "score", "ok", "error")

    def __init__(self, sig, cover=None, album="", duration=None, source="",
                 score=0, ok=False, error=""):
        self.sig = sig
        self.cover = cover
        self.album = album
        self.duration = duration
        self.source = source
        self.score = score
        self.ok = ok
        self.error = error

    def __repr__(self):
        return f"<Cover {self.source} {self.score}分 {self.cover} ok={self.ok}>"


class CoverProvider:
    """异步多源封面检索，接口与 LyricProvider 风格保持一致。"""

    def __init__(self, cache_dir, timeout=(3, 8), disk_cache=True,
                 negative_ttl=1800, retry_interval=20.0):
        self.timeout = timeout
        self.disk_cache = disk_cache
        self.negative_ttl = negative_ttl
        self.retry_interval = retry_interval
        self.cache_dir = cache_dir
        if disk_cache:
            os.makedirs(cache_dir, exist_ok=True)
        self.sources = {
            "netease": NeteaseCover(timeout),
            "qq": QQCover(timeout),
            "kuwo": KuwoCover(timeout),
            "itunes": ItunesCover(timeout),
        }
        self._mem = {}
        self._lock = threading.RLock()
        self._queue = queue.Queue(maxsize=4)
        self._attempts = {}
        self._latest = {}
        self._worker = threading.Thread(target=self._run, name="cover-worker", daemon=True)
        self._worker.start()

    # ---- 缓存 ----
    @staticmethod
    def make_sig(title, artist, platform=""):
        return (normalize_text(title) + "|" + normalize_text(artist)
                + "|" + normalize_text(platform))

    def _cache_path(self, sig):
        digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, "cover_" + digest + ".json")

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

    def _write_cache(self, sig, cover, album, duration, source, score):
        rec = {"ts": time.time(), "cover": cover, "album": album, "duration": duration,
               "source": source, "score": score, "negative": not cover}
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

    # ---- 工作线程 ----
    def _run(self):
        while True:
            try:
                sig, title, artist, platform = self._queue.get()
                if sig is None:
                    continue
                result = self._resolve(sig, title, artist, platform)
                with self._lock:
                    self._latest[sig] = result
            except Exception:
                time.sleep(0.5)

    def _resolve(self, sig, title, artist, platform):
        preferred = PLATFORM_PREFERRED_SOURCE.get(normalize_text(platform))
        order = []
        if preferred and preferred in self.sources:
            order.append(preferred)
        for name in ("netease", "qq", "kuwo", "itunes"):
            if name not in order:
                order.append(name)

        cands = []
        had_error = False
        for name in order:
            src = self.sources[name]
            try:
                c = src.best(title, artist)
            except Exception:
                had_error = True
                continue
            if not c:
                continue
            if name == preferred:
                c.score += PLATFORM_BONUS
            cands.append(c)
            if c.score >= EARLY_ACCEPT_SCORE + PLATFORM_BONUS:
                break       # 首选来源已经很可信，不必再比较

        if not cands:
            if had_error:
                # 网络异常：不写负面缓存，留待下次重试
                return CoverResult(sig, ok=False, error="all sources failed")
            self._write_cache(sig, None, "", None, "", 0)
            return CoverResult(sig, ok=False, error="no candidate")

        cands.sort(key=lambda x: x.score, reverse=True)
        best = cands[0]
        if best.score < MIN_COVER_SCORE:
            if not had_error:
                self._write_cache(sig, None, "", None, "", 0)
            return CoverResult(sig, ok=False, error=f"best score {best.score} < {MIN_COVER_SCORE}")

        self._write_cache(sig, best.cover, best.album, best.duration, best.source, best.score)
        return CoverResult(sig, cover=best.cover, album=best.album, duration=best.duration,
                           source=best.source, score=best.score, ok=True)

    # ---- 对外 ----
    def request(self, title, artist, platform=""):
        """非阻塞投递；已有缓存或处于重试冷却期则直接返回签名。"""
        sig = self.make_sig(title, artist, platform)
        if self._read_cache(sig) is not None:
            return sig
        now = time.time()
        with self._lock:
            last = self._attempts.get(sig)
            if last is not None and now - last < self.retry_interval:
                return sig
            self._attempts[sig] = now
        try:
            self._queue.put_nowait((sig, title, artist, platform))
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait((sig, title, artist, platform))
            except queue.Empty:
                pass
        return sig

    def cached_record(self, title, artist, platform=""):
        """读缓存记录；None 表示尚未完成。"""
        return self._read_cache(self.make_sig(title, artist, platform))

    def cached_cover(self, title, artist, platform=""):
        rec = self._read_cache(self.make_sig(title, artist, platform))
        return rec.get("cover") if rec else None
