#!/usr/bin/env bash
# 市场监控 VPS 一键部署脚本（Ubuntu / Debian）
#
# 用法：
#   1. 先把本项目 clone 到 VPS：
#        git clone https://github.com/tvubhjn/ndx-monitor.git /opt/market-monitor
#   2. 进入目录运行本脚本，传入 QQ 邮箱授权码：
#        cd /opt/market-monitor && bash deploy.sh <16位QQ邮箱授权码>
#
# 脚本会：写入 SMTP 密钥 -> 生成 run.sh 包装器 -> 设置 cron 每5分钟运行 -> 发测试邮件。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SMTP_USER="${SMTP_USER:-2494994336@qq.com}"
SMTP_PASSWORD="${1:-}"

if [ -z "$SMTP_PASSWORD" ]; then
  echo "用法：bash deploy.sh <QQ邮箱授权码16位>"
  echo "示例：bash deploy.sh btsniatrxstidhih"
  exit 1
fi

echo "==> 部署目录：$APP_DIR"

# 1) 检查 Python3
command -v python3 >/dev/null 2>&1 || { echo "[错误] 未找到 python3，请先执行：apt update && apt install -y python3"; exit 1; }

# 2) 确保 tzdata（monitor.py 依赖 America/New_York 时区）
python3 -c "from zoneinfo import ZoneInfo" 2>/dev/null || {
  echo "==> 安装 tzdata ..."
  apt-get update -y >/dev/null 2>&1 || true
  apt-get install -y tzdata >/dev/null 2>&1 || true
}

# 3) 目录
mkdir -p "$APP_DIR/state" "$APP_DIR/logs"

# 4) 写入 SMTP 密钥（权限 600，不进入 git）
cat > "$APP_DIR/.env" <<EOF
SMTP_USER=$SMTP_USER
SMTP_PASSWORD=$SMTP_PASSWORD
EOF
chmod 600 "$APP_DIR/.env"
echo "==> 已写入 SMTP 密钥到 .env（收件人 $SMTP_USER）"

# 5) 生成 run.sh 包装器
cat > "$APP_DIR/run.sh" <<'RUNE'
#!/usr/bin/env bash
set -a
source "$(dirname "$0")/.env"
set +a
cd "$(dirname "$0")"
exec python3 "$1" "${@:2}"
RUNE
chmod +x "$APP_DIR/run.sh"
echo "==> 已生成 run.sh 包装器"

# 6) 设置 cron（每 5 分钟触发；脚本内部按盘前/盘中/盘后自动节流）
(crontab -l 2>/dev/null | grep -v "market-monitor" || true
 echo "*/5 * * * * $APP_DIR/run.sh monitor.py >> $APP_DIR/logs/monitor.log 2>&1"
 echo "*/5 * * * * $APP_DIR/run.sh eth_monitor.py >> $APP_DIR/logs/eth.log 2>&1"
) | crontab -
echo "==> 已设置 cron（每 5 分钟）"

# 7) 发测试邮件验证
echo "==> 发送 ETH 测试邮件 ..."
"$APP_DIR/run.sh" eth_monitor.py --test || echo "[提示] 测试邮件发送失败，请检查授权码是否正确。"

echo ""
echo "✅ 部署完成！"
echo "   每 5 分钟自动运行 NDX + ETH 监控（盘中/盘前/盘后自动变速）。"
echo "   查看日志：tail -f $APP_DIR/logs/monitor.log"
echo "   手动自检 NDX：$APP_DIR/run.sh monitor.py --check"
