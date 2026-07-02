# 翼备（Cloud189-Backup）—— 天翼云盘服务器自动备份与还原系统

每 12 小时自动将服务器的 MySQL 数据库、程序文件、系统配置、已安装软件清单打包上传到天翼云盘。服务器崩溃后，可依靠备份文件在新服务器上完整还原。

## 功能特性

- 全量 MySQL 数据库备份（自动发现所有业务库）
- 程序目录打包（可自定义路径）
- 系统信息采集（OS、内核、端口、防火墙、RPM/Python 包清单、crontab）
- 关键配置文件打包（SSH、Nginx、MySQL、systemd 服务等）
- 自动生成还原指南 `RESTORE_GUIDE.md`
- 双策略认证：refreshToken 自动续期 + SSON Cookie 回退，零维护
- AES-256 加密存储凭证，密钥绑定服务器硬件指纹

## 备份内容（每次 6 个文件）

| 文件 | 内容 |
|------|------|
| `mysql.sql.gz` | 全量数据库备份 |
| `checkin.sql.gz`（等） | 各业务数据库 |
| `system_info.txt` | OS、内核、磁盘、内存、RPM 包清单、Python 包清单、端口、防火墙、crontab |
| `config_backup.tar.gz` | `/etc/ssh`、`/etc/my.cnf`、`/etc/nginx`、systemd 服务、备份脚本自身 |
| `custom_services.txt` | 自定义 systemd 服务文件列表 |
| `RESTORE_GUIDE.md` | 自动生成的服务器还原操作指南 |

## 前置条件

- **服务器系统**：CentOS 7+ / Alibaba Cloud Linux / RHEL 7+
- **Python**：3.8 以上（推荐 3.12+）
- **已安装**：`mysql`、`mysqldump`、`gzip`、`openssl`
- **Python 包**：`httpx`、`cloud189`（SDK，来自 [Aruelius/cloud189](https://github.com/Aruelius/cloud189)）
- **天翼云盘**：已注册，设备锁建议开启

## 快速部署

### 第一步：上传脚本

```bash
scp auto_backup.py root@你的服务器IP:/opt/backup/auto_backup.py
chmod 700 /opt/backup/auto_backup.py
```

### 第二步：安装依赖

```bash
pip3 install httpx cloud189
```

### 第三步：快速配置（推荐）

```bash
bash fix_backup.sh
```

脚本会交互式询问你的 MySQL 密码、服务器 IP、天翼云盘手机号，自动写入配置。

或者手动编辑 `auto_backup.py` 顶部配置区（搜索 `【需修改】` 即可定位所有需修改项）。

### 第四步：获取 SSON Cookie（首次必须）

1. 浏览器登录天翼云盘 `cloud.189.cn`
2. 地址栏输入 `https://e.189.cn` 并回车
3. 按 F12 → Application → Cookies → 找到 `odife.cn` 域名下的 `SSON`
4. 复制 SSON 值（一长串十六进制字符串），在服务器上执行：

```bash
UUID=$(cat /etc/machine-id 2>/dev/null || dmidecode -s system-uuid)
echo "你的SSON值" | openssl enc -aes-256-cbc -pbkdf2 -pass pass:$UUID -out /etc/backup_sson.enc
chmod 600 /etc/backup_sson.enc
```

### 第五步：测试运行

```bash
python3 /opt/backup/auto_backup.py
```

预期输出会显示各数据库备份大小、Cookie 登录成功、上传完成等信息。

### 第六步：设置定时任务

```bash
crontab -e
# 添加（注意替换为你的 python3 路径）：
0 */12 * * * /opt/aiext/bin/python3 /opt/backup/auto_backup.py >> /var/log/cloud_backup_cron.log 2>&1
```

## Token 过期处理

脚本采用 refreshToken 自动续期，理论上永不过期。如果出现 `Token续期失败` 日志，只需从浏览器重新获取一次 SSON Cookie（同第四步），30 秒搞定。

## 安全设计

| 保护层 | 实现方式 |
|--------|---------|
| 天翼云盘密码 | 不在脚本中，用加密的 SSON Cookie 认证 |
| SSON Cookie | AES-256 加密存储，密钥 = 服务器 UUID（换机器解不开） |
| refreshToken | 持久化在 `/etc/backup_token.json`（chmod 600） |
| 所有敏感文件 | chmod 600（仅 root 可读写） |
| 脚本权限 | chmod 700（仅 root 可执行） |

## 从备份还原服务器

备份目录中的 `RESTORE_GUIDE.md` 包含完整的还原步骤，主要流程：

1. 安装系统包（从 `system_info.txt` 的 RPM 包清单批量安装）
2. 还原配置文件（`tar xzf config_backup.tar.gz -C /`）
3. 导入数据库（`gunzip -c mysql.sql.gz | mysql -u root -p`）
4. 还原程序文件
5. 启动服务并验证

## 文件说明

| 文件 | 说明 |
|------|------|
| `auto_backup.py` | 备份脚本主文件 |
| `fix_backup.sh` | 快速配置辅助脚本 |
| `README.md` | 本说明文档 |
| `开发日志.md` | 开发过程中遇到的问题与解决方案记录 |

## 免责声明

本项目仅供学习交流使用。脚本使用了天翼云盘的非官方 API 接口（通过第三方 [cloud189 SDK](https://github.com/Aruelius/cloud189)），使用者需自行遵守天翼云盘的用户协议和相关法律法规。因使用本项目产生的任何后果，由使用者自行承担。

## 开源许可

本项目采用 MIT 许可证，详见 [LICENSE](LICENSE) 文件。
