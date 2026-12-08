# 坂道 & 仆青全媒体抓图助手（PC + 手机 LAN PWA）

专为 **樱坂46（sakurazaka46.com）**、**日向坂46（hinatazaka46.com）**、**乃木坂46（nogizaka46.com）** 与 **僕が見たかった青空 / 仆青（bokuao.com）** 打造的跨平台多端媒体聚合与极速原图抓取工具。支持 **Windows / macOS / Linux** 本地部署，并支持手机同 Wi-Fi Safari PWA 扫码即用。

## 核心特性

1. **中文名 / 简称 / 外号极速抓图 & 专属成员主页**
   - 内置四团全部现役成员中文译名、常见简称、外号、罗马音与异体字模糊匹配（支持在线或 CLI 自定义）。
   - 多线程下载官方最高清原图，按相对目录 `downloads/<团体>/<成员中文名>/<日期>_<ID>_<标题>/` 归档，并保留正文 `post.txt`、双语译文 `post_zh.txt` 与 `meta.json`。
   - 点击任意成员进入 **成员专属主页（Member Hub）**，一站汇总她的本地原图相册、博客、Instagram、TikTok 与 YouTube 匹配视频，首次进入自动同步最新内容。

2. **多平台支持：博客 / Instagram / TikTok / YouTube / X 第三方**
   - **官方博客**：支持连续时间线防断层与按需「加载更多（+10 篇）」历史翻页缓存。
   - **成员 Instagram**：自动从官网发现个人 IG，支持 Carousel 多图与高清 MP4 原视频下载、HTTP `206 Range` 流式播放与 ZIP 一键打包。
   - **官方 TikTok**：自动识别成员 `#Tag`，支持 HD 无水印 MP4 原视频下载与内嵌播放。
   - **官方 YouTube**：聚合四团 7 个官方频道，自动匹配成员标签与缩略图缓存（纯浏览模式）。
   - **X / 第三方关联账号 & 话题**：免登录聚合各团官方/冠番 X 账号与热门 `#Tag`，支持自定义增删来源、原图保存、双语翻译及粘贴推文链接直接抓取（**仅在进入页面或手动点击时控频刷新，不做后台定时轮询**）。

3. **高频实用交互与多端通知**
   - **一键复制全部图片发 QQ / 微信**：支持 Windows（`CF_HDROP`）与 macOS（AppleScript）多文件剪贴板复制，贴入 QQ / 微信按粘贴键即可一次发送全部原图。
   - **博客 / IG / X 双语中文翻译**：默认免 Key 翻译，也支持配置 OpenAI / DeepSeek / Ollama 兼容 API，译文永久缓存并写入 `post_zh.txt`。
   - **切页后台自动刷新与控频保护**：切换分类 Tab 自动带防抖（800ms）、并发互斥与分类独立冷却窗口。
   - **多端实时推送**：Web SSE 实时推送、Windows 桌面弹窗、Bark（iOS）、Telegram、Server酱、PushPlus、Discord、飞书、钉钉、企业微信与自定义 Webhook。
   - **10 GB 本地 LRU 磁盘缓存**：缓存列表、详情、封面与头像，支持 ETag / `304 Not Modified` 复用与客户端 Gzip 压缩；与 `downloads/` 永久保存目录完全隔离。

---

## 快速开始

### 1. 环境准备

需要 **Python 3.10+**（推荐同时安装 `pyqrcode` 以生成手机扫码二维码）：

```bash
pip install -r requirements.txt
# 可选：开启手机访问二维码 SVG 生成
pip install pyqrcode
```

### 2. 启动 Web 控制台（推荐）

- **Windows（有控制台窗口）**：双击 `start_web.bat`（支持旧后台进程自动接管）
- **Windows（无窗口静默后台）**：双击 `start_bg_silent.vbs` 启动，双击 `stop_bg_silent.vbs` 停止；若手机无法访问，可右键以管理员身份运行 `open_firewall_port.bat` 放行端口
- **macOS / Linux**：
  ```bash
  chmod +x start_web.sh
  ./start_web.sh
  ```
- **通用命令行**：
  ```bash
  python blog_tool.py web --open
  ```

启动后本机访问 `http://127.0.0.1:8765`，手机在同一局域网 Wi-Fi 下扫描右上角「📱 手机访问」二维码即可在 Safari 中以 PWA 模式全屏使用。

### 3. 常用 CLI 指令

```bash
# 博客快速抓图与翻译
python blog_tool.py grab 瞳月 --open
python blog_tool.py grab 小光 --translate
python blog_tool.py translate 瞳月

# 搜索成员 / 自定义简称
python blog_tool.py search 阳子
python blog_tool.py alias 瞳月 小月亮

# Instagram 发现与抓取
python blog_tool.py ig sync-handles
python blog_tool.py ig grab 寿司 --translate --open

# TikTok 同步与下载
python blog_tool.py tiktok sync --pages 2
python blog_tool.py tiktok grab 桃实 --open

# 查看与清理缓存
python blog_tool.py cache stats
python blog_tool.py cache clear --expired-only
```

---

## 配置与环境变量

首次运行会自动创建 `data/config.json`（格式参考仓库根目录的 [config.example.json](config.example.json)）。所有路径均默认采用项目内相对路径，便于整包迁移与开源分享：

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `SAKAMICHI_DATA_DIR` | 数据库与配置存放目录 | `./data` |
| `SAKAMICHI_DOWNLOAD_DIR` | 原图与视频保存目录 | `./downloads` |
| `SAKAMICHI_CACHE_DIR` | 磁盘缓存目录 | `./data/cache` |
| `SAKAMICHI_HOST` | Web 服务监听地址 | `0.0.0.0` |
| `SAKAMICHI_PORT` | Web 服务端口 | `8765` |
| `SAKAMICHI_PROXY` | HTTP 代理地址 | 空（直连） |

> 隐私说明：`.gitignore` 已默认排除 `data/`、`downloads/`、`*.db`、`*.log` 等本地运行时文件，开源或分享仓库时不会带入个人配置、代理或缓存数据。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，仅用于个人学习与粉丝向公开信息归档浏览。
