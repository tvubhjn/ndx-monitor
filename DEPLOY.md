# 实时监控 VPS 部署指南

GitHub Actions 免费版的定时任务会被降频（每天只跑 1~2 次），做不到实时。改用一台海外 VPS 常驻运行，可做到真正的 5 分钟级实时监控。

## 为什么用 VPS

| | GitHub Actions（旧） | VPS 常驻（新） |
|---|---|---|
| 触发频率 | 实际每天 1~2 次（被降频） | 每 5 分钟，稳定 |
| 实时性 | 差 | ✅ 盘前/盘中/盘后实时 |
| 成本 | 免费 | 约 ¥30~45/月 |

## 一、买一台 VPS（二选一）

### 推荐：腾讯云轻量应用服务器（香港）
- 香港 IP，访问 Gate / 币安 / GitHub 都无障碍，距大陆近、SSH 快
- 支付宝 / 微信支付
- 配置建议：**2 核 2G，Ubuntu 22.04 LTS**（约 ¥30~45/月）
- 购买入口：腾讯云官网 → 轻量应用服务器 → 地域选「香港」→ 镜像选「Ubuntu 22.04」

### 备选：阿里云轻量（香港/新加坡）
- 同理，地域选香港或新加坡，镜像 Ubuntu 22.04

> 只要满足两点即可：① 海外 IP（能访问 Gate.io）② 系统是 Ubuntu/Debian（有 Python3 和 crontab）。

## 二、部署（约 3 分钟）

买好后拿到 VPS 的 **公网 IP + root 密码**，用任意 SSH 工具（或云厂商网页控制台的「远程登录」）连上去，粘贴以下命令：

```bash
# 1. 克隆项目
git clone https://github.com/tvubhjn/ndx-monitor.git /opt/market-monitor

# 2. 一键部署（把最后的 16 位授权码换成你的 QQ 邮箱授权码）
cd /opt/market-monitor && bash deploy.sh btsniatrxstidhih
```

`deploy.sh` 会自动完成：
1. 检查 Python3 + 时区数据
2. 写入 SMTP 密钥（`.env`，权限 600，不进 git）
3. 生成 `run.sh` 包装器
4. 设置 cron（每 5 分钟运行 NDX + ETH 两个监控）
5. 发一封 ETH 测试邮件验证

**看到「邮件发送：成功」且 QQ 邮箱收到测试信 = 全部搞定。**

## 三、常用命令

```bash
# 看实时日志
tail -f /opt/market-monitor/logs/monitor.log    # NDX 监控
tail -f /opt/market-monitor/logs/eth.log        # ETH 监控

# 手动自检（不打乱定时）
/opt/market-monitor/run.sh monitor.py --check
/opt/market-monitor/run.sh eth_monitor.py --check

# 改阈值 / 冷却时间
nano /opt/market-monitor/config.json            # NDX：个股±4%、宽基ETF±0.4%、振幅≥5%、冷却60分
nano /opt/market-monitor/eth_config.json        # ETH：±0.7%、冷却20分

# 改完后无需重启，下一个 5 分钟周期自动生效
```

## 四、原理说明

- **调度**：cron 每 5 分钟触发一次 `monitor.py` 和 `eth_monitor.py`
- **变速**：`monitor.py` 内部按美股时段自动节流——盘前每 5 分钟、盘中每 15 分钟、盘后每 10 分钟、休市跳过（靠 `state/last_run.json` 记录上次运行时间）
- **冷却**：同一标的触发后，`state/alerts.json` 记录时间，冷却期内不重复发（NDX 60 分钟、ETH 20 分钟）
- **数据源**：Gate.io 公开行情接口（免费、无需 key）
- **邮件**：QQ 邮箱 SMTP（`smtp.qq.com:465`，SSL）
