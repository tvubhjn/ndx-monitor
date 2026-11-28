#!/usr/bin/env bash
# 加载 SMTP 密钥后运行监控脚本（供 cron 调用）
set -a
source "$(dirname "$0")/.env"
set +a
cd "$(dirname "$0")"
exec python3 "$1" "${@:2}"
