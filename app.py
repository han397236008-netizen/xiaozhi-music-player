#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小智点歌台 —— 基于 ESP32 固件所用的私有音乐接口的桌面点歌软件

原理：
  1) POST {base}/GetMusicRequestIdV2  {"control":"next","keyword":"歌名"}  -> request_id
  2) POST {base}/PlayMusic            {"requestId":"..."}                -> 私有封装流
     流格式：一串 TLV 包  [type:u8][len:u24 大端][payload]
       type 1 : Opus 数据（首两包是 OpusHead / OpusTags，其余是 Opus 音频帧）
       type 2 : 时长(ms)    type 3 : 采样率    type 4 : 帧时长(ms)
       type 7 : 歌曲 id     type 8 : 歌名      type 9 : LRC 歌词
  3) 把 Opus 帧重新封装成标准 Ogg Opus，交给浏览器 <audio> 原生播放。

只用 Python 标准库，无需安装任何第三方包。
"""

import json
import io
import os
import socket
import struct
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ============ 可修改的配置 ============
def _load_device_mac():
    """设备身份（你那台 ESP32 / 音箱的 MAC）。
    优先取环境变量 XZ_DEVICE_MAC，其次取同目录 device_mac.txt 的第一行。"""
    mac = (os.environ.get("XZ_DEVICE_MAC") or "").strip()
    if mac:
        return mac
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(here, "device_mac.txt"), "r", encoding="utf-8") as f:
            return f.readline().strip()
    except OSError:
        return ""


DEVICE_MAC = _load_device_mac()            # 不要写死在代码里，放到 device_mac.txt
BASE_MAIN = "http://101.35.234.159/Xiaozhi/api/Volcengine"   # 主地址
BASE_BACKUP = "http://118.89.191.41/Xiaozhi/api/Volcengine"  # 备用地址
PORT = 8899
# =====================================

HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
    "Device-Id": DEVICE_MAC,
    "Client-Id": DEVICE_MAC,
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}

CACHE = {}          # request_id -> {"ogg": bytes, "title": str, "duration": float, "lrc": str}
CACHE_LOCK = threading.Lock()

# 下载格式依赖：libsndfile(soundfile) 自带 MP3 与 WAV 编码，没装就只提供 OGG 原始流
try:
    import soundfile as _sf
    HAS_SF = True
    HAS_MP3 = "MP3" in _sf.available_formats()
except Exception:
    HAS_SF = HAS_MP3 = False
HAS_WAV = HAS_SF


def _decode_ogg(ogg_bytes: bytes):
    """Ogg Opus -> (int16 PCM, 采样率)"""
    import soundfile as sf
    with sf.SoundFile(io.BytesIO(ogg_bytes)) as f:
        return f.read(dtype="int16"), f.samplerate


def ogg_to_mp3(ogg_bytes: bytes) -> bytes:
    """转成标准 MP3（MPEG Layer III），任何播放器都能直接打开"""
    import soundfile as sf
    data, sr = _decode_ogg(ogg_bytes)
    buf = io.BytesIO()
    sf.write(buf, data, sr, format="MP3", subtype="MPEG_LAYER_III")
    return buf.getvalue()


def ogg_to_wav(ogg_bytes: bytes) -> bytes:
    """转成 16bit PCM WAV，无损容器，通用性最好但体积大"""
    import soundfile as sf
    data, sr = _decode_ogg(ogg_bytes)
    buf = io.BytesIO()
    sf.write(buf, data, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# ---------------------------------------------------------------- Ogg 封装
def _crc_table():
    table = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if (r & 0x80000000) else (r << 1) & 0xFFFFFFFF
        table.append(r)
    return table


_CRC_TABLE = _crc_table()


def ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


def ogg_page(packet: bytes, serial: int, seq: int, granule: int,
             bos: bool = False, eos: bool = False) -> bytes:
    if len(packet) > 255:
        raise ValueError("packet too large for single segment")
    htype = (0x02 if bos else 0x00) | (0x04 if eos else 0x00)
    head = (b"OggS" + bytes([0, htype]) + struct.pack("<q", granule)
            + struct.pack("<I", serial) + struct.pack("<I", seq)
            + b"\x00\x00\x00\x00" + bytes([1, len(packet)]))
    page = head + packet
    return page[:22] + struct.pack("<I", ogg_crc(page)) + page[26:]


def parse_tlv_stream(blob: bytes):
    """拆开私有封装，返回 (元信息 dict, opus 包列表)"""
    meta = {"duration_ms": 0, "sample_rate": 24000, "frame_ms": 60, "title": "", "lrc": "", "song_id": ""}
    packets = []
    i, n = 0, len(blob)
    while i + 4 <= n:
        typ = blob[i]
        size = (blob[i + 1] << 16) | (blob[i + 2] << 8) | blob[i + 3]
        body = blob[i + 4:i + 4 + size]
        if len(body) < size:
            break
        if typ == 1:
            packets.append(body)
        elif typ == 2 and size >= 4:
            meta["duration_ms"] = struct.unpack("<I", body[:4])[0]
        elif typ == 3 and size >= 4:
            meta["sample_rate"] = struct.unpack("<I", body[:4])[0]
        elif typ == 4 and size >= 4:
            meta["frame_ms"] = struct.unpack("<I", body[:4])[0]
        elif typ == 7:
            meta["song_id"] = body.decode("utf-8", "replace").strip("\x00")
        elif typ == 8:
            meta["title"] = body.decode("utf-8", "replace").strip("\x00")
        elif typ == 9:
            meta["lrc"] = body.decode("utf-8", "replace").strip("\x00")
        i += 4 + size
    return meta, packets


def build_ogg(meta, packets, serial=0x1A2B3C4D) -> bytes:
    """OpusHead / OpusTags / 音频帧 -> 标准 Ogg Opus"""
    if not packets or not packets[0].startswith(b"OpusHead"):
        raise ValueError("不是预期的 Opus 流")
    head = packets[0]
    preskip = struct.unpack("<H", head[10:12])[0] if len(head) >= 12 else 312
    audio = packets[2:] if len(packets) > 1 and packets[1].startswith(b"OpusTags") else packets[1:]

    total_ms = meta.get("duration_ms") or 0
    if audio and total_ms:
        spp = max(1, (total_ms * 48) // len(audio))       # 每包 48kHz 采样数
    else:
        spp = int(meta.get("frame_ms", 60) * 48)

    out = [ogg_page(head, serial, 0, 0, bos=True)]
    seq = 1
    if len(packets) > 1 and packets[1].startswith(b"OpusTags"):
        out.append(ogg_page(packets[1], serial, seq, 0))
        seq += 1

    granule = preskip
    for idx, pkt in enumerate(audio):
        granule = preskip + (idx + 1) * spp
        out.append(ogg_page(pkt, serial, seq, granule, eos=(idx == len(audio) - 1)))
        seq += 1
    return b"".join(out)


# ---------------------------------------------------------------- 上游接口
def _post(base: str, path: str, payload: dict, raw: bool = False, timeout: int = 25):
    url = base.rstrip("/") + path
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=HEADERS, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        if raw:
            return body
        return json.loads(body.decode("utf-8", "replace"))


def _get(base: str, path: str, timeout: int = 20):
    url = base.rstrip("/") + path
    req = urllib.request.Request(url, headers=HEADERS, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def fetch_playlist(base: str):
    """GET /GetPlayList —— 返回当前关键词匹配到的所有歌曲"""
    res = _get(base, "/GetPlayList")
    items = []
    for it in res.get("data", []) or []:
        items.append({
            "name": it.get("name", "") or "",
            "singer": it.get("singer", "") or "",
            "album": it.get("album", "") or "",
            "musicId": str(it.get("musicId", "") or ""),
            "status": it.get("status", "") or "",
        })
    return items


def request_song(keyword: str, base: str):
    """点歌：返回 (request_id, message, title)"""
    res = None
    last_err = None
    for b in (base, BASE_BACKUP if base == BASE_MAIN else BASE_MAIN):
        try:
            res = _post(b, "/GetMusicRequestIdV2", {"control": "next", "keyword": keyword})
            break
        except Exception as exc:      # 主地址失败自动切备用
            last_err = exc
            continue
    if res is None:
        raise RuntimeError(f"点歌接口请求失败：{last_err}")
    rid = res.get("request_id")
    if not rid:
        raise RuntimeError(res.get("message") or "没有拿到 request_id")
    return rid, res.get("message", ""), res.get("title") or ""


def fetch_song(rid: str, base: str) -> dict:
    """取音频流并封装成 Ogg"""
    blob = None
    last_err = None
    for b in (base, BASE_BACKUP if base == BASE_MAIN else BASE_MAIN):
        try:
            blob = _post(b, "/PlayMusic", {"requestId": rid}, raw=True)
            break
        except Exception as exc:
            last_err = exc
            continue
    if blob is None:
        raise RuntimeError(f"取音频失败：{last_err}")

    meta, packets = parse_tlv_stream(blob)
    ogg = build_ogg(meta, packets)
    info = {
        "ogg": ogg,
        "title": meta.get("title") or "未知歌曲",
        "duration": round((meta.get("duration_ms") or 0) / 1000.0, 1),
        "lrc": meta.get("lrc") or "",
        "song_id": meta.get("song_id") or "",
    }
    with CACHE_LOCK:
        CACHE[rid] = info
    return info
