# 小智点歌台

在 Windows 电脑上，用你那台「小智」ESP32 网络收音机同款的私有音乐接口，点播歌曲、看同步歌词、导出 MP3。
纯 Python 标准库 + 一个网页界面，不用装任何第三方包（可选装 `soundfile` 以支持导出 MP3/WAV）。

> 界面：深色单页，顶部搜索框 + 主备线路切换，左侧播放器与播放记录，右侧同步歌词；搜索后下方弹出候选列表。

## 它能干什么

- **搜索 + 候选列表**：输入歌名或歌手，下拉框列出服务器匹配到的全部版本（歌名 / 歌手 / 专辑），点哪首放哪首
- **播放**：把服务器返回的私有封装音频流在本地重封装成标准 **Ogg Opus**，浏览器 `<audio>` 直接播
- **歌词**：读取流里的 LRC，右侧滚动并逐行高亮
- **播放记录**：一次会话里放过的歌都在，点一下重播
- **下载**：默认导出 **MP3**（24 kHz 单声道，MPEG Layer III），也可选 WAV / OGG
- **双线路**：主地址、备用地址一键切换

## 快速开始

1. 装 Python 3.9+（Windows 上勾选 Add to PATH）
2. （可选）`pip install soundfile` —— 装了才能导出 MP3 / WAV，不装只能下 OGG
3. 复制 `device_mac.example.txt` 为 `device_mac.txt`，把里面那行改成你那台设备的 MAC：
   ```
   1c:db:d4:aa:b0:b4
   ```
4. 双击 `启动点歌台.bat`，浏览器会自动打开 `http://127.0.0.1:8899/`

命令行方式：

```bash
set XZ_DEVICE_MAC=1c:db:d4:aa:b0:b4
python app.py
```

## 配置

| 位置 | 说明 |
| --- | --- |
| `device_mac.txt` / 环境变量 `XZ_DEVICE_MAC` | 设备身份，接口的 `Device-Id`、`Client-Id` 两个请求头都用它 |
| `app.py` 顶部 `BASE_MAIN` / `BASE_BACKUP` | 主 / 备服务器地址 |
| `PORT` | 默认 8899，被占用会自动顺延 |

> 设备身份没有公开的注册渠道，它就是固件里烧进去的那台设备的 MAC。换设备就换这一行。

## 工作原理

接口本身只提供 POST，浏览器直接打开就是 404 / 405，所以需要一个本地中转：

1. `POST {base}/GetMusicRequestIdV2`，body `{"control":"next","keyword":"歌名"}` → 拿到 `request_id`
2. `POST {base}/PlayMusic`，body `{"requestId":"..."}` → 返回一段私有封装流
3. 流是连续的 TLV 包：`[type:u8][len:u24 大端][payload]`

| type | 含义 |
| --- | --- |
| 1 | Opus 数据（前两包是 OpusHead / OpusTags，其后是音频帧） |
| 2 | 时长（毫秒） |
| 3 | 采样率（24000） |
| 4 | 帧时长（60 ms） |
| 7 | 歌曲 id |
| 8 | 歌名（UTF-8） |
| 9 | LRC 歌词 |

4. 程序把 type 1 的帧按「1 packet = 1 page」重封装成 Ogg Opus（自带 CRC32，多项式 `0x04C11DB7`），
   再按需用 libsndfile 解码成 PCM，写成 MP3 / WAV。

本地路由：

| 路径 | 作用 |
| --- | --- |
| `/` | 网页界面 |
| `/api/ping` | 返回设备身份、线路、可用下载格式 |
| `/api/search?kw=&base=` | 搜索候选列表 |
| `/api/play?kw=&base=` | 点歌 + 取流 + 重封装 + 缓存 |
| `/api/audio?rid=` | 输出音频（支持 Range，可拖动进度条） |
| `/api/download?rid=&fmt=mp3\|wav\|ogg` | 下载，文件名用 `filename*=UTF-8''` 输出中文歌名 |

## 已知限制

- **服务器只按关键词匹配，不支持按歌曲 id / 索引精确点播。**
  试过 `musicId`、`MUSIC_` 前缀、`play_type=id`、`/PlayMusic` 直传 id、`/SetCurrentMusic`、`GetPlayList?index=` 等，
  服务端一律返回当前播放的那首。所以点候选列表里的冷门版本时，实际可能放到别的版本 ——
  界面会提示「服务器只按关键词匹配，实际播的是《…》」，不会闷着不吭声。
- 曲库内容与音频版权归原服务方与唱片公司所有。
- 本项目只是把「设备本来就会发」的请求搬到电脑上做可视化，接口随时可能变。

## 免责声明

仅供个人学习与自用设备调试。请勿用于分发受版权保护的音频，也不要拿别人的设备身份去请求。
