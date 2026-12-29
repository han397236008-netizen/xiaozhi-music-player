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
