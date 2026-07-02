#!/bin/bash
# 翼备自动备份修复脚本
# 功能: 自动配置 auto_backup.py 中的关键参数 + 设置定时任务
# 执行方式: bash fix_backup.sh
#
# ================================================================
# 【使用前必看】本脚本会询问你以下信息：
#   1. MySQL root 密码
#   2. 服务器公网 IP
#   3. 天翼云盘手机号（可选，也可手动编辑 /etc/backup_env）
# ================================================================

echo "==================================="
echo "翼备自动备份 - 快速配置脚本"
echo "==================================="

# 1. 获取用户输入
echo ""
read -p "请输入 MySQL root 密码: " MYSQL_PWD
read -p "请输入服务器公网 IP: " SERVER_IP
read -p "请输入天翼云盘手机号: " PHONE_NUM

# 2. 写入 MySQL 密码到脚本
echo ""
echo "[1/4] 配置 MySQL 密码..."
if grep -q "YOUR_MYSQL_PASSWORD" /opt/backup/auto_backup.py; then
    sed -i "s|MYSQL_PASSWORD = 'YOUR_MYSQL_PASSWORD'|MYSQL_PASSWORD = '${MYSQL_PWD}'|g" /opt/backup/auto_backup.py
    echo "  OK MySQL 密码已写入"
else
    echo "  SKIP MySQL 密码已配置过，跳过"
fi

# 3. 写入服务器 IP
echo "[2/4] 配置服务器 IP..."
if grep -q "YOUR_SERVER_IP" /opt/backup/auto_backup.py; then
    sed -i "s|YOUR_SERVER_IP|${SERVER_IP}|g" /opt/backup/auto_backup.py
    echo "  OK 服务器 IP 已写入"
else
    echo "  SKIP 服务器 IP 已配置过，跳过"
fi

# 4. 写入天翼云盘手机号
echo "[3/4] 配置天翼云盘账号..."
if [ -n "$PHONE_NUM" ]; then
    echo "CLOUD_USER=${PHONE_NUM}" > /etc/backup_env
    chmod 600 /etc/backup_env
    echo "  OK 天翼云盘手机号已写入 /etc/backup_env"
else
    echo "  SKIP 未输入手机号，请手动配置 /etc/backup_env"
fi

# 5. 配置定时任务
echo "[4/4] 配置定时任务..."
CRON_CMD="0 */12 * * * /opt/aiext/bin/python3 /opt/backup/auto_backup.py >> /var/log/cloud_backup_cron.log 2>&1"

if crontab -l 2>/dev/null | grep -q "auto_backup.py"; then
    echo "  SKIP 定时任务已存在"
else
    (crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
    echo "  OK 定时任务已添加 (每12小时执行一次)"
fi

# 6. 验证
echo ""
echo "--- 验证配置 ---"
echo ""
echo "MySQL 密码:"
grep -n "MYSQL_PASSWORD = " /opt/backup/auto_backup.py | head -1

echo ""
echo "服务器 IP:"
grep -n "SERVER_IP = " /opt/backup/auto_backup.py | head -1

echo ""
echo "天翼云盘账号:"
cat /etc/backup_env 2>/dev/null || echo "(未配置)"

echo ""
echo "定时任务:"
crontab -l 2>/dev/null | grep auto_backup || echo "(无定时任务)"

echo ""
echo "==================================="
echo "配置完成！"
echo "==================================="
echo ""
echo "接下来请手动完成以下步骤："
echo "  1. 获取 SSON Cookie（参见 README.md 第三步）"
echo "  2. 运行测试: /opt/aiext/bin/python3 /opt/backup/auto_backup.py"
echo "  3. 查看日志: tail -f /var/log/cloud_backup.log"
