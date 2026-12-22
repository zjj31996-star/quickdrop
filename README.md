# QuickDrop — 跨网络个人文字 / 截图 / 大文件互传

轻量、低内存、免局域网依赖的 PC ↔ Android 跨网络互传工具。

## 架构特点
- **后端**：FastAPI + Uvicorn 单进程 + SQLite (WAL)，systemd 硬限额 `MemoryMax=120M`、`OOMScoreAdjust=500`。
- **分片流式传输**：默认 `4 MB` 分片流式写入（突破 Cloudflare 免费版 100 MB 单请求限制，全程低内存），支持断点重试与 `Range` 流式下载。
- **实时信令**：WebSocket 25 秒心跳保活（适配 Cloudflare），以 SQLite 为事实源，断线重连自动补拉离线内容，支持在线状态与已送达回执。
- **安全与防爆盘**：
  - 主口令 / 5 分钟一次性 6 位扫码配对码换发 32 字节设备 Token（DB 仅存 SHA256 哈希，支持一键吊销）。
  - 配对接口 IP 限频防爆破；下载使用 5 分钟单文件临时票据；磁盘按随机 UUID 存储防路径穿越。
  - 单文件上限 `200 MB`、总暂存上限 `2 GB`、系统盘保护水位 `3 GB`、`24 小时` 自动清理过期文件与残余分片。
- **前端**：零外部依赖响应式单页 + PWA，支持 PC 端拖拽上传与全局 `Ctrl+V` 粘贴截图/文本、Android 手机相册/文件上传与扫码配对。

## 本地开发测试
```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
$env:QD_MASTER_PASS="test-pass-1234"
.venv/Scripts/uvicorn backend.main:app --host 127.0.0.1 --port 18900
```
