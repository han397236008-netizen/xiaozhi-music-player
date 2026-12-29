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


# ---------------------------------------------------------------- 前端页面
INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小智点歌台</title>
<style>
  :root{ --bg:#0b1020; --card:#151a2e; --card2:#1c2340; --line:#2a3355;
         --txt:#eaeefb; --dim:#8b95b8; --accent:#5b8cff; --accent2:#9d6bff; }
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;
       color:var(--txt);background:radial-gradient(1200px 700px at 15% -10%,#1b2450 0%,transparent 60%),
       radial-gradient(900px 600px at 100% 0%,#2a1b45 0%,transparent 55%),var(--bg);}
  .wrap{max-width:980px;margin:0 auto;padding:28px 20px 60px}
  header{display:flex;align-items:baseline;gap:12px;margin-bottom:22px;flex-wrap:wrap}
  h1{font-size:24px;margin:0;letter-spacing:1px}
  .sub{color:var(--dim);font-size:13px}
  .search{display:flex;gap:10px;margin-bottom:20px;flex-wrap:wrap}
  .searchbox{position:relative;flex:1 1 320px;min-width:220px;display:flex}
  .search input{flex:1;min-width:200px;padding:14px 16px;border-radius:14px;border:1px solid var(--line);
       background:var(--card);color:var(--txt);font-size:15px;outline:none;transition:.2s}
  .search input:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(91,140,255,.18)}
  .suggest{position:absolute;left:0;right:0;top:calc(100% + 10px);max-height:330px;overflow:auto;
       background:var(--card2);border:1px solid var(--line);border-radius:16px;padding:8px;
       box-shadow:0 24px 50px rgba(0,0,0,.55);z-index:30}
  .suggest .hd{font-size:12px;color:var(--dim);padding:6px 10px 8px}
  .suggest .it{display:flex;justify-content:space-between;align-items:center;gap:10px;
       padding:9px 12px;border-radius:10px;cursor:pointer}
  .suggest .it:hover{background:rgba(91,140,255,.16)}
  .suggest .it.on{background:rgba(91,140,255,.24)}
  .suggest .it .n{font-size:14px}
  .suggest .it .n em{font-style:normal;color:var(--dim);font-size:12px;margin-left:8px}
  .suggest .it .m{font-size:12px;color:var(--dim);white-space:nowrap;max-width:42%;overflow:hidden;text-overflow:ellipsis}
  .search select{padding:0 12px;border-radius:14px;border:1px solid var(--line);background:var(--card);color:var(--dim);font-size:13px}
  .btn{border:0;border-radius:14px;padding:14px 22px;font-size:15px;cursor:pointer;
       background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;font-weight:600;transition:.2s}
  .btn:hover{filter:brightness(1.12)}
  .btn:disabled{opacity:.55;cursor:not-allowed}
  .grid{display:grid;grid-template-columns:1.15fr .85fr;gap:18px}
  @media(max-width:760px){.grid{grid-template-columns:1fr}}
  .card{background:linear-gradient(180deg,var(--card2),var(--card));border:1px solid var(--line);
        border-radius:20px;padding:20px}
  .now{display:flex;flex-direction:column;gap:14px}
  .title{font-size:22px;font-weight:700;line-height:1.35;word-break:break-all}
  .meta{color:var(--dim);font-size:13px}
  audio{width:100%;margin-top:6px;filter:invert(.92) hue-rotate(180deg)}
  .ctrl{display:flex;gap:10px;flex-wrap:wrap;margin-top:4px}
  .mini{background:var(--card2);border:1px solid var(--line);color:var(--txt);border-radius:12px;
        padding:10px 16px;font-size:14px;cursor:pointer}
  .mini:hover{border-color:var(--accent)}
  .status{margin-top:10px;font-size:13px;color:var(--dim);min-height:18px}
  .status.err{color:#ff8a8a}
  .lyric{height:340px;overflow:auto;line-height:2.05;font-size:15px;color:var(--dim);
         scroll-behavior:smooth;padding-right:6px}
  .lyric div{padding:2px 4px;border-radius:8px;transition:.2s}
  .lyric div.on{color:#fff;background:rgba(91,140,255,.18);font-weight:600}
  .hist{margin-top:18px}
  .hist h3{font-size:14px;color:var(--dim);font-weight:500;margin:0 0 10px}
  .hist ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px;max-height:190px;overflow:auto}
  .hist li{display:flex;justify-content:space-between;gap:12px;padding:10px 14px;border-radius:12px;
           background:var(--card);border:1px solid var(--line);cursor:pointer;font-size:14px}
  .hist li:hover{border-color:var(--accent)}
  .hist li span:last-child{color:var(--dim);font-size:12px;white-space:nowrap}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>小智点歌台</h1>
    <div class="sub">输入歌名或歌手，回车即可点播 · 曲库来自酷我</div>
  </header>

  <div class="search">
    <div class="searchbox">
      <input id="kw" placeholder="搜歌名 / 歌手，例如：稻香、起风了、孤勇者" autocomplete="off">
      <div class="suggest" id="suggest" hidden></div>
    </div>
    <select id="base">
      <option value="main">主地址</option>
      <option value="backup">备用地址</option>
    </select>
    <button class="btn" id="go">点播</button>
  </div>

  <div class="grid">
    <div class="card now">
      <div class="title" id="title">还没有播放</div>
      <div class="meta" id="meta">输入歌名开始点歌</div>
      <audio id="player" controls preload="auto"></audio>
      <div class="ctrl">
        <button class="mini" id="prev">上一首</button>
        <button class="mini" id="next">下一首</button>
        <button class="mini" id="again">重播</button>
        <select class="mini" id="fmt"><option value="mp3">MP3</option><option value="wav">WAV</option><option value="ogg">OGG</option></select>
        <button class="mini" id="dl">下载</button>
      </div>
      <div class="status" id="status"></div>
    </div>
    <div class="card">
      <div class="lyric" id="lyric"><div>歌词会显示在这里</div></div>
    </div>
  </div>

  <div class="hist">
    <h3>播放记录</h3>
    <ul id="hist"></ul>
  </div>
</div>

<script>
const $ = s => document.querySelector(s);
const player = $('#player');
let history = [];      // {rid,title,duration,lrc,url}
let idx = -1;
let lyricLines = [];
let curLine = -1;

function setStatus(msg, isErr){
  const el = $('#status');
  el.textContent = msg || '';
  el.className = 'status' + (isErr ? ' err' : '');
}

function parseLrc(text){
  const out = [];
  text.split(/\r?\n/).forEach(line=>{
    const m = line.match(/^\[(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\](.*)$/);
    if(m){
      const t = (+m[1])*60 + (+m[2]) + (m[3] ? +('0.'+m[3]) : 0);
      const txt = m[4].trim();
      if(txt) out.push({t, txt});
    }
  });
  out.sort((a,b)=>a.t-b.t);
  return out;
}

function renderLyric(lrc){
  const box = $('#lyric');
  lyricLines = parseLrc(lrc || '');
  curLine = -1;
  if(!lyricLines.length){ box.innerHTML = '<div>这首歌暂无歌词</div>'; return; }
  box.innerHTML = lyricLines.map((l,i)=>`<div data-i="${i}">${l.txt.replace(/</g,'&lt;')}</div>`).join('');
}

function syncLyric(){
  if(!lyricLines.length) return;
  const t = player.currentTime;
  let k = -1;
  for(let i=0;i<lyricLines.length;i++){ if(lyricLines[i].t <= t + 0.15) k = i; else break; }
  if(k === curLine) return;
  curLine = k;
  const box = $('#lyric');
  box.querySelectorAll('div').forEach(d=>d.classList.remove('on'));
  if(k >= 0){
    const el = box.querySelector(`div[data-i="${k}"]`);
    if(el){ el.classList.add('on'); el.scrollIntoView({block:'center', behavior:'smooth'}); }
  }
}

function renderHist(){
  const ul = $('#hist');
  ul.innerHTML = history.map((h,i)=>
    `<li data-i="${i}"><span>${h.title}</span><span>${h.duration ? h.duration + 's' : ''}</span></li>`).join('');
  ul.querySelectorAll('li').forEach(li=>{
    li.onclick = ()=> play(i);
  });
}

function play(i){
  if(i < 0 || i >= history.length) return;
  idx = i;
  const h = history[i];
  $('#title').textContent = h.title;
  $('#meta').textContent = h.duration ? `时长 ${h.duration} 秒` : '';
  renderLyric(h.lrc);
  player.src = h.url;
  player.play().catch(()=>{});
}

function esc(s){ return (s || '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }

let suggestions = [];

function renderSuggest(items, kw){
  const box = $('#suggest');
  suggestions = items.slice();
  if(!items.length){
    box.innerHTML = '<div class="hd">没有找到匹配的歌曲，换个关键词试试</div>';
    box.hidden = false;
    return;
  }
  box.innerHTML = `<div class="hd">「${esc(kw)}」匹配 ${items.length} 首，点一首播放</div>` +
    items.map((it, i) => `<div class="it" data-i="${i}">
        <span class="n">${esc(it.name)}<em>${esc(it.singer)}</em></span>
        <span class="m">${esc(it.album)}</span>
      </div>`).join('');
  box.hidden = false;
  box.querySelectorAll('.it').forEach(el => { el.onclick = () => pick(+el.dataset.i, el); });
}

async function playByKeyword(kw, clickedName){
  setStatus('正在点歌…');
  const r = await fetch(`/api/play?kw=${encodeURIComponent(kw)}&base=${$('#base').value}`);
  const j = await r.json();
  if(!j.ok) throw new Error(j.error || '点歌失败');
  history.unshift({rid:j.rid, title:j.title, duration:j.duration, lrc:j.lrc,
                   url:`/api/audio?rid=${encodeURIComponent(j.rid)}`});
  renderHist();
  play(0);
  const base0 = (clickedName || '').replace(/\s*[（(].*?[)）]\s*$/, '').trim();
  if(base0 && j.title && !j.title.includes(base0)){
    setStatus(`服务器只按关键词匹配，实际播的是《${j.title}》`);
  } else {
    setStatus(j.message || '开始播放');
  }
  return j;
}

async function search(kw, autoPlay = true){
  if(!kw.trim()){ setStatus('先输入歌名或歌手', true); return; }
  const base = $('#base').value;
  $('#go').disabled = true;
  setStatus('搜索中…');
  try{
    const r = await fetch(`/api/search?kw=${encodeURIComponent(kw)}&base=${base}`);
    const j = await r.json();
    if(!j.ok) throw new Error(j.error || '搜索失败');
    renderSuggest(j.items || [], kw);
    if(autoPlay && (j.items || []).length){
      await playByKeyword(kw);                     // 第一个结果：直接用原关键词点播
    }else if(autoPlay){
      setStatus('没有搜到这首歌');
    }else{
      setStatus(`匹配到 ${(j.items || []).length} 首`);
    }
  }catch(e){
    setStatus(e.message || '出错', true);
  }finally{
    $('#go').disabled = false;
  }
}

async function pick(i, el){
  const it = suggestions[i];
  if(!it) return;
  document.querySelectorAll('#suggest .it').forEach(d => d.classList.remove('on'));
  if(el) el.classList.add('on');
  const kw = `${it.name} ${it.singer}`.trim();
  try{ await playByKeyword(kw, it.name); }catch(e){ setStatus(e.message || '点歌失败', true); }
}

document.addEventListener('click', e => {
  if(!e.target.closest('.searchbox')) $('#suggest').hidden = true;
});

$('#go').onclick = ()=> search($('#kw').value);
$('#kw').addEventListener('keydown', e=>{ if(e.key === 'Enter') search($('#kw').value); });
$('#next').onclick = ()=>{ if(idx > 0) play(idx-1); else setStatus('已经是第一首了'); };
$('#prev').onclick = ()=>{ if(idx >=0 && idx < history.length-1) play(idx+1); else setStatus('没有更早的记录了'); };
$('#again').onclick = ()=>{ if(idx >= 0){ player.currentTime = 0; player.play(); } };
$('#dl').onclick = ()=>{
  if(idx < 0 || !history[idx]){ setStatus('先点一首歌再下载', true); return; }
  const h = history[idx], fmt = $('#fmt').value;
  const a = document.createElement('a');
  a.href = `/api/download?rid=${encodeURIComponent(h.rid)}&fmt=${fmt}`;
  document.body.appendChild(a); a.click(); a.remove();
  setStatus(`已开始下载：${h.title}.${fmt}`);
};
fetch('/api/ping').then(r=>r.json()).then(j=>{
  const sel = $('#fmt');
  if(!j.mp3){ const o = sel.querySelector('option[value="mp3"]'); if(o) o.remove(); }
  if(!j.wav){ const o = sel.querySelector('option[value="wav"]'); if(o) o.remove(); }
  if(!j.mp3) sel.value = j.wav ? 'wav' : 'ogg';
}).catch(()=>{});
player.addEventListener('timeupdate', syncLyric);
player.addEventListener('ended', ()=>{ if(idx > 0) play(idx-1); });
player.addEventListener('error', ()=> setStatus('播放失败，换一首试试', true));

// 支持带歌名直接打开：http://127.0.0.1:8899/?kw=晴天
const q0 = new URLSearchParams(location.search).get('kw');
if(q0){ $('#kw').value = q0; search(q0); }
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- HTTP 服务
class Handler(BaseHTTPRequestHandler):
    server_version = "XiaozhiMusic/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path == "/api/search":
            kw = (qs.get("kw") or [""])[0].strip()
            base = BASE_BACKUP if (qs.get("base") or ["main"])[0] == "backup" else BASE_MAIN
            if not kw:
                self._json({"ok": False, "error": "关键词为空"}, 200)
                return
            try:
                rid, message, _ = request_song(kw, base)
                items = fetch_playlist(base)
                self._json({"ok": True, "rid": rid, "message": message, "items": items})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, 200)
            return

        if path == "/api/play":
            kw = (qs.get("kw") or [""])[0]
            base = BASE_BACKUP if (qs.get("base") or ["main"])[0] == "backup" else BASE_MAIN
            try:
                rid, message, title = request_song(kw, base)
                info = fetch_song(rid, base)
                self._json({
                    "ok": True, "rid": rid, "message": message,
                    "title": info["title"] if info["title"] != "未知歌曲" else (title or kw),
                    "duration": info["duration"], "lrc": info["lrc"],
                })
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, 200)
            return

        if path == "/api/audio":
            rid = (qs.get("rid") or [""])[0]
            with CACHE_LOCK:
                info = CACHE.get(rid)
            if not info:
                self._json({"ok": False, "error": "没有这首缓存，请重新点播"}, 404)
                return
            data = info["ogg"]
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                try:
                    a, b = rng[6:].split("-", 1)
                    start = int(a) if a else 0
                    end = int(b) if b else len(data) - 1
                    end = min(end, len(data) - 1)
                    chunk = data[start:end + 1]
                    self._send(206, chunk, "audio/ogg",
                               {"Accept-Ranges": "bytes",
                                "Content-Range": f"bytes {start}-{end}/{len(data)}"})
                    return
                except Exception:
                    pass
            self._send(200, data, "audio/ogg", {"Accept-Ranges": "bytes"})
            return

        if path == "/api/download":
            rid = (qs.get("rid") or [""])[0]
            fmt = (qs.get("fmt") or ["ogg"])[0].lower()
            with CACHE_LOCK:
                info = CACHE.get(rid)
            if not info:
                self._json({"ok": False, "error": "这首歌不在缓存里，请重新点播后再下载"}, 404)
                return
            title = "".join(c for c in (info["title"] or "song") if c not in '\\/:*?"<>|').strip() or "song"
            try:
                if fmt == "mp3":
                    if not HAS_MP3:
                        self._json({"ok": False, "error": "当前环境不支持 MP3 编码，请改用 WAV 或 OGG"}, 501)
                        return
                    body, ext, ctype = ogg_to_mp3(info["ogg"]), "mp3", "audio/mpeg"
                elif fmt == "wav":
                    if not HAS_WAV:
                        self._json({"ok": False, "error": "未安装 soundfile，暂不支持 WAV"}, 501)
                        return
                    body, ext, ctype = ogg_to_wav(info["ogg"]), "wav", "audio/wav"
                else:
                    body, ext, ctype = info["ogg"], "ogg", "audio/ogg"
            except Exception as exc:
                self._json({"ok": False, "error": f"转换失败：{exc}"}, 500)
                return
            fname = f"{title}.{ext}"
            disp = ("attachment; filename=\"song.%s\"; filename*=UTF-8''%s"
                    % (ext, urllib.parse.quote(fname)))
            self._send(200, body, ctype, {"Content-Disposition": disp})
            return

        if path == "/api/ping":
            self._json({"ok": True, "device": DEVICE_MAC, "main": BASE_MAIN,
                        "backup": BASE_BACKUP, "mp3": HAS_MP3, "wav": HAS_WAV})
            return

        self._json({"ok": False, "error": "not found"}, 404)


def pick_port(start):
    for p in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


def main():
    if not DEVICE_MAC:
        print("！没有找到设备身份（MAC）。")
        print("  请在同目录新建 device_mac.txt，写入你那台设备的 MAC（一行，如 1c:db:d4:aa:b0:b4），")
        print("  或设置环境变量 XZ_DEVICE_MAC 后再运行。")
        try:
            input("按回车退出…")
        except EOFError:
            pass
        return
    port = pick_port(PORT)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"小智点歌台已启动：{url}")
    print(f"设备身份：{DEVICE_MAC}")
    print(f"主地址：{BASE_MAIN}")
    print(f"备用地址：{BASE_BACKUP}")
    print("关闭此窗口即退出。")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()
