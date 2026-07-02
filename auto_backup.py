#!/usr/bin/env python3
"""
天翼云盘自动备份脚本（完整还原版）
功能: 备份MySQL数据库 + 程序文件 + 系统配置 + 包清单 + 还原指南 → 上传天翼云盘
      目标: 服务器崩溃后，依靠备份材料可在新服务器完整还原
用法: python3 /opt/backup/auto_backup.py
定时: crontab -e 添加 0 */12 * * * /opt/aiext/bin/python3 /opt/backup/auto_backup.py >> /var/log/cloud_backup_cron.log 2>&1

================================================================
【部署前必看】需要修改的配置项（搜索 "【需修改】" 即可定位）：
  1. MYSQL_PASSWORD  → 你的 MySQL root 密码
  2. CLOUD_USER      → 你的天翼云盘手机号
  3. SERVER_IP       → 你的服务器公网 IP
  4. BACKUP_PATHS    → 需要备份的目录（按需调整）
  5. PYTHON_SITE_PKG → Python 3.12 的 site-packages 路径（如不同）
================================================================
"""
import sys, os, time, json, re, gzip, subprocess, glob as gb, tarfile, io

# 【需修改】Python site-packages 路径，根据你的实际安装位置修改
PYTHON_SITE_PKG = '/opt/aiext/lib64/python3.12/site-packages'
sys.path.insert(0, PYTHON_SITE_PKG)

import httpx
from cloud189.auth import CloudAuthClient
from cloud189.utils import rsa_encrypt
from cloud189.client import CloudClient
from cloud189.constants import WEB_URL

# ==================== 【需修改】配置区 ====================

# MySQL 配置
MYSQL_USER = 'root'
MYSQL_PASSWORD = 'YOUR_MYSQL_PASSWORD'  # 【需修改】替换为你的 MySQL root 密码，例如: 'MyStr0ngP@ss!'

# 天翼云盘配置（Cookie 模式，无需填写密码）
CLOUD_PASS = ''  # Cookie 模式不需要明文密码

# 从环境文件 /etc/backup_env 读取用户名
try:
    with open('/etc/backup_env') as _f:
        CLOUD_USER = ''
        for _l in _f:
            if 'CLOUD_USER=' in _l:
                CLOUD_USER = _l.strip().split('=', 1)[1]
except:
    CLOUD_USER = 'YOUR_PHONE_NUMBER'  # 【需修改】替换为你的天翼云盘手机号，例如: '13800138000'

# 服务器 IP（用于还原指南中的标注，非必需）
SERVER_IP = 'YOUR_SERVER_IP'  # 【需修改】替换为你的服务器公网 IP，例如: '1.2.3.4'

# 备份相关路径
BACKUP_DIR = '/opt/backup'
TEMP_DIR = '/tmp/cloud_backup'
RETAIN_DAYS = 7  # 本地备份保留天数

# 【需修改】需要备份的程序目录，根据你的实际部署路径调整
BACKUP_PATHS = [
    '/var/www',
    '/home',
    '/www',
    '/root/app',
    '/opt/app',
    '/srv',
]

# ==================== 日志 ====================
def log(msg):
    timestamp = time.strftime('%Y-%m-%d %H:%M:%S')
    line = f'[{timestamp}] {msg}'
    print(line)
    with open('/var/log/cloud_backup.log', 'a') as f:
        f.write(line + '\n')

# ==================== 持久化 Token 存储 ====================
TOKEN_FILE = '/etc/backup_token.json'

class _FileTokenStore:
    """文件持久化 token 存储，替代 SDK 默认的 MemoryStore
    保存 refreshToken → 每次运行自动续期 → 无需反复获取 SSON Cookie"""
    def get(self):
        try:
            with open(TOKEN_FILE) as f:
                return json.load(f)
        except:
            return None
    def update(self, data):
        with open(TOKEN_FILE, 'w') as f:
            json.dump(data, f)
        os.chmod(TOKEN_FILE, 0o600)

def _machine_uid():
    """获取机器唯一标识（多策略兼容）
    优先 /etc/machine-id → dmidecode → hostname → 'unknown'"""
    # 方法1: 读取 /etc/machine-id（最可靠，所有 Linux 系统都有）
    try:
        if os.path.exists('/etc/machine-id'):
            with open('/etc/machine-id') as f:
                mid = f.read().strip()
                if mid:
                    return mid
    except:
        pass

    # 方法2: 使用 dmidecode（如果存在）
    try:
        result = subprocess.run(['dmidecode', '-s', 'system-uuid'],
                                capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            uuid = result.stdout.strip()
            if uuid:
                return uuid
    except:
        pass

    # 方法3: 使用 hostname（备用方案）
    try:
        result = subprocess.run(['hostname'], capture_output=True, text=True)
        if result.returncode == 0:
            return result.stdout.strip()
    except:
        pass

    return 'unknown'

def _get_sson():
    """从加密文件读取 SSON Cookie (机器指纹绑定，仅首次/回退时使用)"""
    return subprocess.run(
        ['openssl', 'enc', '-aes-256-cbc', '-pbkdf2', '-d',
         '-pass', f'pass:{_machine_uid()}', '-in', '/etc/backup_sson.enc'],
        capture_output=True, text=True).stdout.strip()

# ==================== 登录天翼云盘 ====================
def login_cloud():
    """登录天翼云盘
    优先 refreshToken 自动续期（零维护）→ SSON Cookie 回退（首次用）→ 均失败则报错"""
    log('登录天翼云盘...')

    token_store = _FileTokenStore()
    saved = token_store.get()

    # 策略1: 用持久化的 refreshToken 自动续期
    if saved and saved.get('refreshToken'):
        log('  尝试 refreshToken 续期...')
        try:
            auth = CloudAuthClient()
            refresh_result = auth.refresh_token(saved['refreshToken'])
            new_refresh = refresh_result.get('refreshToken', '')
            new_access = refresh_result.get('accessToken', '')
            if not new_access:
                raise Exception("refresh_token 返回空 accessToken")

            # 用新 accessToken 获取 session
            session_data = auth.login_by_access_token(new_access)
            token_store.update({
                'accessToken': new_access,
                'refreshToken': new_refresh or saved['refreshToken'],
                'expiresIn': int(time.time() * 1000) + refresh_result.get('expiresIn', 86400) * 1000,
            })

            # 创建 client 验证
            client = CloudClient({
                'username': CLOUD_USER,
                'password': '_token_auth_',
                'token': token_store,
            })
            files = client.get_all_files(-11)
            log(f'  Token续期成功! (根目录{len(files)}项)')
            return client
        except Exception as e:
            log(f'  Token续期失败: {e}')

    # 策略2: 回退到 SSON Cookie 登录
    log('  使用 Cookie 登录...')
    sson = _get_sson()
    if not sson or len(sson) < 50:
        raise Exception("无法续期token且SSON Cookie无效, 请重新获取Cookie")

    client = CloudClient({
        'username': CLOUD_USER,
        'password': '_cookie_auth_',
        'ssonCookie': sson,
        'token': token_store,
    })

    for domain in ['.189.cn', '.cloud.189.cn', '.e.189.cn', 'cloud.189.cn']:
        try:
            client.session.cookies.set('SSON', sson, domain=domain, path='/')
        except:
            pass

    try:
        files = client.get_all_files(-11)
        log(f'  Cookie登录成功 (根目录{len(files)}项)')
    except Exception as e:
        log(f'  Cookie已过期: {e}')
        raise Exception("所有登录方式均失败, 请更新SSON Cookie")

    return client

# ==================== 备份MySQL ====================
def backup_mysql(backup_path):
    """备份所有数据库"""
    log('备份MySQL数据库...')

    # 获取所有数据库列表
    try:
        result = subprocess.run(
            ['mysql', f'-u{MYSQL_USER}', f'-p{MYSQL_PASSWORD}', '-e', 'SHOW DATABASES;'],
            capture_output=True, text=True, timeout=30
        )
        databases = [db for db in result.stdout.strip().split('\n')[1:]
                    if db and db not in ('information_schema', 'performance_schema', 'sys')]
        log(f'  数据库列表: {databases}')
    except Exception as e:
        log(f'  获取数据库列表失败: {e}')
        databases = []
        for db in ['mysql', 'wechat_app', 'miniprogram', 'wxapp']:
            try:
                r = subprocess.run(['mysql', f'-u{MYSQL_USER}', f'-p{MYSQL_PASSWORD}', '-e', f'USE {db};'],
                                 capture_output=True, timeout=10)
                if r.returncode == 0:
                    databases.append(db)
            except:
                pass

    if not databases:
        # 备份所有数据库
        db_file = os.path.join(backup_path, 'all_databases.sql.gz')
        cmd = f'mysqldump -u{MYSQL_USER} -p{MYSQL_PASSWORD} --all-databases --single-transaction --quick 2>/dev/null | gzip > {db_file}'
        os.system(cmd)
        if os.path.exists(db_file):
            size = os.path.getsize(db_file)
            log(f'  全量备份完成: {size:,} bytes')
    else:
        for db in databases:
            db_file = os.path.join(backup_path, f'{db}.sql.gz')
            cmd = f'mysqldump -u{MYSQL_USER} -p{MYSQL_PASSWORD} --single-transaction --quick {db} 2>/dev/null | gzip > {db_file}'
            os.system(cmd)
            if os.path.exists(db_file):
                size = os.path.getsize(db_file)
                log(f'  数据库 {db}: {size:,} bytes')
            else:
                log(f'  数据库 {db}: 备份失败!')

# ==================== 备份程序文件 ====================
def backup_files(backup_path):
    """备份指定目录"""
    log('备份程序文件...')

    for path in BACKUP_PATHS:
        if not os.path.isdir(path):
            continue

        # 跳过空目录
        try:
            if not os.listdir(path):
                continue
        except:
            continue

        # 创建 tar.gz
        safe_name = path.replace('/', '_').lstrip('_')
        tar_path = os.path.join(backup_path, f'files{safe_name}.tar.gz')

        try:
            with tarfile.open(tar_path, 'w:gz') as tar:
                for root, dirs, files in os.walk(path):
                    # 排除不需要的目录
                    dirs[:] = [d for d in dirs if d not in ('.git', 'node_modules', '__pycache__', '.npm', '.cache')]
                    for f in files:
                        # 排除日志和临时文件
                        if f.endswith(('.log', '.tmp', '.pid', '.lock')):
                            continue
                        full = os.path.join(root, f)
                        try:
                            tar.add(full, arcname=full)
                        except:
                            pass
            size = os.path.getsize(tar_path)
            log(f'  目录 {path}: {size:,} bytes')
        except Exception as e:
            log(f'  目录 {path}: 打包失败 {e}')

# ==================== 备份系统信息 ====================
def backup_system_info(backup_path):
    """备份系统信息 + 所有关键配置文件 + 包清单"""
    log('备份系统信息...')
    info_file = os.path.join(backup_path, 'system_info.txt')

    with open(info_file, 'w', encoding='utf-8') as f:
        f.write(f'备份时间: {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
        f.write(f'服务器IP: {SERVER_IP}\n')
        f.write(f'服务器UUID: {_machine_uid()}\n')

        # === 基础信息 ===
        f.write(f'\n{"="*50}\n系统信息\n{"="*50}\n')
        for cmd, label in [
            ('cat /etc/os-release', 'OS版本'),
            ('uname -a', '内核'),
            ('hostnamectl 2>/dev/null', '主机名'),
            ('timedatectl 2>/dev/null', '时区'),
        ]:
            r = os.popen(cmd).read().strip()
            f.write(f'\n--- {label} ---\n{r}\n')

        # === 资源 ===
        f.write(f'\n{"="*50}\n磁盘\n{"="*50}\n')
        f.write(os.popen('df -h').read())
        f.write(f'\n{"="*50}\n磁盘分区\n{"="*50}\n')
        f.write(os.popen('lsblk -f 2>/dev/null').read())
        f.write(f'\n{"="*50}\n内存\n{"="*50}\n')
        f.write(os.popen('free -h').read())
        f.write(f'\n{"="*50}\nCPU\n{"="*50}\n')
        f.write(os.popen('lscpu 2>/dev/null | head -20').read())

        # === 运行时服务 ===
        f.write(f'\n{"="*50}\n运行的服务\n{"="*50}\n')
        f.write(os.popen('systemctl list-units --type=service --state=running --no-legend 2>/dev/null').read())
        f.write(f'\n{"="*50}\n自启动服务\n{"="*50}\n')
        f.write(os.popen('systemctl list-unit-files --type=service --state=enabled --no-legend 2>/dev/null').read())

        # === 用户和组 ===
        f.write(f'\n{"="*50}\n用户列表\n{"="*50}\n')
        f.write(os.popen("cat /etc/passwd | grep -E '/bin/(bash|sh)'").read())
        f.write(f'\n{"="*50}\n组列表\n{"="*50}\n')
        f.write(os.popen('cat /etc/group 2>/dev/null').read())

        # === 网络 ===
        f.write(f'\n{"="*50}\n网络端口\n{"="*50}\n')
        f.write(os.popen('ss -tlnp 2>/dev/null').read())
        f.write(f'\n{"="*50}\n防火墙规则\n{"="*50}\n')
        f.write(os.popen('iptables-save 2>/dev/null').read() or '(空)')
        f.write(f'\n{"="*50}\nhosts\n{"="*50}\n')
        f.write(os.popen('cat /etc/hosts 2>/dev/null').read())

        # === 包清单（还原时用 yum install） ===
        f.write(f'\n{"="*50}\nRPM包清单(还原用)\n{"="*50}\n')
        f.write(os.popen("rpm -qa --qf '%{NAME}\n' 2>/dev/null | sort").read())
        f.write(f'\n{"="*50}\nPython包清单\n{"="*50}\n')
        f.write(os.popen('pip3 list --format=freeze 2>/dev/null').read() or os.popen('pip list --format=freeze 2>/dev/null').read())

        # === 定时任务 ===
        f.write(f'\n{"="*50}\nCrontab (root)\n{"="*50}\n')
        f.write(os.popen('crontab -l 2>/dev/null').read() or '(空)')

    log(f'  系统信息: {os.path.getsize(info_file):,} bytes')

    # === 打包关键配置文件 ===
    log('备份关键配置...')
    config_dirs = [
        '/etc/my.cnf', '/etc/my.cnf.d', '/etc/mysql',
        '/etc/nginx', '/etc/ssh', '/etc/systemd/system',
        '/etc/security',
    ]
    config_tar = os.path.join(backup_path, 'config_backup.tar.gz')
    with tarfile.open(config_tar, 'w:gz') as tar:
        for path in config_dirs:
            if os.path.exists(path):
                try:
                    tar.add(path, arcname=path)
                except:
                    pass
        # 单独添加备份相关文件
        for fpath in ['/etc/backup_env', '/etc/backup_sson.enc', '/etc/backup_token.json',
                       '/opt/backup/auto_backup.py', '/etc/fstab']:
            if os.path.exists(fpath):
                try:
                    tar.add(fpath, arcname=fpath)
                except:
                    pass
    log(f'  配置文件: {os.path.getsize(config_tar):,} bytes')

    # === 导出 systemd 自定义服务文件清单 ===
    svc_file = os.path.join(backup_path, 'custom_services.txt')
    with open(svc_file, 'w') as f:
        f.write('# 自定义systemd服务，还原时需复制到 /etc/systemd/system/\n')
        r = os.popen("find /etc/systemd/system -name '*.service' -o -name '*.timer' 2>/dev/null").read()
        f.write(r or '(无自定义服务)')

    # === 生成还原指南 ===
    restore_guide = os.path.join(backup_path, 'RESTORE_GUIDE.md')
    with open(restore_guide, 'w', encoding='utf-8') as f:
        f.write(f"""# 服务器还原指南
> 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}
> 服务器IP: {SERVER_IP}

## 前置条件
- 一台新的 Alibaba Cloud Linux 3 (或 CentOS 8/RHEL 8) 服务器
- 已安装 Python 3.12+ 和 pip

## 还原步骤

### 1. 安装系统包
```bash
# 从 system_info.txt 中提取 RPM 包名并批量安装
grep -A 99999 'RPM包清单' system_info.txt | tail -n +2 | xargs yum install -y
# 或者只安装关键包:
yum install -y mysql-server nginx python3 python3-pip git vim wget curl
```

### 2. 安装 Python 包
```bash
pip3 install -r <(grep -A 99999 'Python包清单' system_info.txt | tail -n +2)
```

### 3. 还原 MySQL
```bash
systemctl start mysqld
# 设置 root 密码
mysql -u root -e "ALTER USER 'root'@'localhost' IDENTIFIED BY '你的新密码';"
# 导入数据
gunzip -c mysql.sql.gz | mysql -u root -p
gunzip -c checkin.sql.gz | mysql -u root -p
```

### 4. 还原配置文件
```bash
tar xzf config_backup.tar.gz -C /
systemctl daemon-reload
```

### 5. 还原程序文件
```bash
tar xzf files_home.tar.gz -C /
tar xzf files_var_www.tar.gz -C /
# ... 其他文件tar
```

### 6. 启动服务
```bash
systemctl enable --now mysqld
# 根据"自启动服务"列表逐一启用
```

### 7. 配置防火墙
- 阿里云安全组: 放行 22, 80, 443 及其他你需要的端口
- 本地 iptables: 见 system_info.txt 中的防火墙规则

### 8. 设置定时任务
```bash
crontab -e  # 粘贴 system_info.txt 中的 Crontab 内容
```

### 9. 验证
```bash
systemctl status mysqld
ss -tlnp  # 检查端口
mysql -u root -p -e "SHOW DATABASES;"
```
""")
    log(f'  还原指南: {os.path.getsize(restore_guide):,} bytes')

# ==================== 上传 ====================
def upload_to_cloud(client, local_path):
    """上传目录到天翼云盘"""
    log('上传到天翼云盘...')

    # 确保备份目录存在
    backup_folder_id = None
    files = client.get_all_files(-11)
    for item in files:
        if item.get('is_folder') and item.get('name') == '服务器自动备份':
            backup_folder_id = int(item['id'])
            break

    if not backup_folder_id:
        resp = client.session.post(
            f'{WEB_URL}/api/open/file/createFolder.action',
            data={'parentFolderId': -11, 'folderName': '服务器自动备份'},
        )
        result = resp.json()
        if result.get('res_code') == 0:
            backup_folder_id = result['id']
        else:
            raise Exception(f"创建备份目录失败: {result}")

    # 按日期创建子目录
    date_str = time.strftime('%Y-%m-%d_%H%M')
    date_folder_name = date_str

    # 创建日期目录
    resp = client.session.post(
        f'{WEB_URL}/api/open/file/createFolder.action',
        data={'parentFolderId': backup_folder_id, 'folderName': date_folder_name},
    )
    date_result = resp.json()
    if date_result.get('res_code') != 0 and 'exists' not in str(date_result.get('res_message', '')).lower():
        log(f'  创建日期目录可能失败: {date_result}')
        # Fallback: 查找已有目录
        files2 = client.get_all_files(backup_folder_id)
        for item in files2:
            if item.get('name') == date_folder_name:
                date_folder_id = int(item['id'])
                break
        else:
            date_folder_id = backup_folder_id  # 直接放根目录
    else:
        date_folder_id = date_result.get('id', backup_folder_id)

    # 上传所有文件
    uploaded = 0
    failed = 0
    total_size = 0

    for fname in os.listdir(local_path):
        fpath = os.path.join(local_path, fname)
        if not os.path.isfile(fpath):
            continue

        fsize = os.path.getsize(fpath)
        total_size += fsize

        try:
            # SDK的get_name()会自动追加原文件扩展名，所以rename只传不带扩展名的名字
            rename_base = os.path.splitext(fname)[0] if os.path.splitext(fname)[1] else fname
            result = client.upload(fpath, date_folder_id, rename=rename_base)
            uploaded += 1
            log(f'  OK {fname} ({fsize:,} bytes)')
        except Exception as e:
            failed += 1
            log(f'  FAIL {fname}: {e}')

    log(f'上传完成: {uploaded}个成功, {failed}个失败, 总计{total_size:,} bytes')

# ==================== 清理 ====================
def cleanup():
    """清理旧备份"""
    log(f'清理{RETAIN_DAYS}天前的本地备份...')
    import shutil

    old_pattern = os.path.join(BACKUP_DIR, 'backup_*')
    for d in gb.glob(old_pattern):
        if os.path.isdir(d):
            mtime = os.path.getmtime(d)
            if time.time() - mtime > RETAIN_DAYS * 86400:
                shutil.rmtree(d)
                log(f'  已删除: {d}')

    # 清理临时目录
    for d in gb.glob(os.path.join(TEMP_DIR, '*')):
        if os.path.isdir(d):
            age = time.time() - os.path.getmtime(d)
            if age > 86400:  # 1天
                import shutil
                shutil.rmtree(d, ignore_errors=True)
                log(f'  已清理临时目录: {d}')

# ==================== 主流程 ====================
def main():
    log('=' * 60)
    log('开始备份任务')
    log('=' * 60)

    start_time = time.time()

    try:
        # 1. 创建临时目录
        date_str = time.strftime('%Y%m%d_%H%M%S')
        work_dir = os.path.join(TEMP_DIR, f'backup_{date_str}')
        os.makedirs(work_dir, exist_ok=True)

        # 2. 备份
        backup_mysql(work_dir)
        backup_files(work_dir)
        backup_system_info(work_dir)

        # 3. 登录并上传
        client = login_cloud()
        upload_to_cloud(client, work_dir)

        # 4. 清理
        cleanup()

        elapsed = time.time() - start_time
        log(f'备份完成! 耗时: {elapsed:.1f}秒')
        log('=' * 60)

    except Exception as e:
        log(f'备份失败: {e}')
        import traceback
        log(traceback.format_exc())

if __name__ == '__main__':
    main()
