# LanPrint

**把一台只能插线的 USB 打印机，变成整个局域网都能用的网页打印机。**

办公室的打印机不支持 Wi-Fi、只能接电脑，LanPrint 跑在那台常开的 Linux 机器上，把 CUPS 包装成一个局域网网页：电脑、手机打开浏览器，上传文档就能打印——不用装驱动，不用配共享，也不用让打印机支持网络。

![打印页面](docs/screenshot.png)

## 功能

- **浏览器直接用**：电脑、手机都行，不需要安装任何软件或驱动
- **文档直传**：PDF、Word、Excel、PPT、纯文本、PostScript；Office 文档自动经 LibreOffice 转成 PDF
- **打印选项**：份数、页码范围、一张纸打几页（2/4/6/9 合一）、仅奇数页 / 仅偶数页（手动双面）
- **自动去掉末尾空白页**：Word 文档结尾常多出一张空白页，提交前自动检测并去掉
- **访问密码**：进入打印页需要密码，提示语可自定义（例如“密码同办公网密码”）
- **实时任务状态**：排队中 / 打印中 / 已完成，排队中的任务可以取消
- **管理后台**：修改访问密码、修改后台密码、删除或清空打印记录
- **低权限运行**：独立系统用户 + systemd 沙箱，开机自启

## 工作原理

```
浏览器（局域网内任意设备）
   │  http://<服务器IP>:18080   上传文档
   ▼
LanPrint（Flask + waitress，systemd 服务，低权限用户 lanprint）
   │  识别文件：PDF / 文本直接交给 CUPS；Office 先用 LibreOffice 转成 PDF
   │  提交前去掉文档末尾的空白页
   ▼
CUPS 队列 ── 过滤器链 ── HP ULD 驱动（rastertospl）── USB ── HP Laser 105a
```

## 环境要求

| 组件 | 说明 |
|---|---|
| Linux + CUPS | 已在 Ubuntu 24.04 验证 |
| Python 3.10+ | 运行 LanPrint |
| `python3-cups` | pycups，操作 CUPS 队列 |
| `poppler-utils` | 检查空白页时渲染 PDF（`pdftoppm`） |
| LibreOffice | 可选，打印 Office 文档需要 |
| HP ULD 驱动 | 打印 HP Laser 10x 系列需要，见[打印机驱动](#打印机驱动) |

## 快速开始

```bash
git clone <仓库地址> LanPrint
cd LanPrint
sudo bash deploy/install.sh
```

脚本会依次：创建系统用户 `lanprint` → 把代码装到 `/opt/lanprint` 并建好虚拟环境 → 安装 systemd 服务（开机自启）→ 在 UFW 中对本网段放行端口 → 启动服务。重复执行即为升级。

浏览器打开 `http://<服务器IP>:18080/`。首次启动会随机生成后台密码并写入日志：

```bash
journalctl -u lanprint | grep 后台初始密码
```

用这个密码登录 `http://<服务器IP>:18080/admin`，设置访问密码后即可使用。

## 打印机驱动

以 **HP Laser 105a** 为例。这一系列（Laser 101/105/107/108 等）是 HP 收购三星打印业务后的贴牌机，使用三星 SPL 打印语言，**HPLIP 不支持**，需要安装 HP 的 ULD（Unified Linux Driver）。换新机器或重装系统时按下面步骤重来。

1. 插上 USB 线，确认内核认出了打印机：

   ```bash
   lsusb          # 应能看到 HP Laser 105a（03f0:02a3）
   ls /dev/usb/   # 应有 lp0，由内核的 usblp 驱动创建
   ```

2. 下载并安装 HP ULD。注意安装包虽然叫 `.tar.gz`，实际是未压缩的 tar：

   ```bash
   curl -fL -o uld-hp.tar \
     https://ftp.hp.com/pub/softlib/software13/printers/laserMFP100/uld-hp_V1.00.39.17_00.33.tar.gz
   sudo mkdir -p /usr/local/src/hpuld
   sudo tar -xf uld-hp.tar -C /usr/local/src/hpuld
   cd /usr/local/src/hpuld/uld
   sudo SKIP_EULA_PAGER=1 AGREE_EULA=y CONFIGURE_FIREWALL=n sh ./install-printer.sh
   ```

   三个环境变量让安装脚本免交互：`AGREE_EULA=y` 表示同意 HP 许可协议；`CONFIGURE_FIREWALL=n` 跳过防火墙配置（USB 打印用不到，也避免安装脚本改动现有防火墙）。装完的内容：

   | 内容 | 位置 |
   |---|---|
   | 过滤器 `rastertospl`、`pstosecps`，后端 `smfpnetdiscovery` | 链接进 `/usr/lib/cups/filter/`、`/usr/lib/cups/backend/` |
   | 驱动库 | `/opt/smfp-common/printer/` |
   | PPD | `/opt/hewlett-packard/printer/share/ppd/`，链接进 `/usr/share/cups/model/uld-hewlett-packard` |

3. 创建打印队列。队列名要和 `/etc/lanprint.env` 里的 `LANPRINT_PRINTER` 一致：

   ```bash
   lpadmin -p HP_Laser_105a -E \
     -v "usb://HP/Laser%20101-105?serial=<serial>" \
     -m uld-hewlett-packard/HP_Laser_101_105.ppd \
     -o PageSize=A4 -D "HP Laser 105a (USB)" -L "Office"
   lpadmin -d HP_Laser_105a
   lpadmin -p HP_Laser_105a -o printer-error-policy=retry-job
   ```

   设备 URI 里的 serial 用 `lpinfo -v | grep usb:` 查这台打印机的实际值。`retry-job` 让打印失败（缺纸、关机、文件损坏）时任务每 30 秒重试、最多 5 次，而不是把整个队列停掉。

4. 验证驱动链路（会实际打出一张测试页）：

   ```bash
   lp /usr/share/cups/data/default-testpage.pdf
   lpstat -W completed -o    # 任务出现在已完成列表、纸出来即通
   ```

卸载驱动：先 `lpadmin -x HP_Laser_105a` 删掉队列，再执行 `cd /usr/local/src/hpuld/uld && sudo sh uninstall-printer.sh`。

## 配置

配置文件是 `/etc/lanprint.env`（权限 600，里面有密码），首次安装时从 `deploy/lanprint.env` 生成。改完执行：

```bash
sudo systemctl restart lanprint
```

| 变量 | 默认值 | 说明 |
|---|---|---|
| `LANPRINT_PORT` | `18080` | 监听端口 |
| `LANPRINT_PRINTER` | `HP_Laser_105a` | CUPS 队列名；留空则使用 CUPS 的系统默认队列 |
| `LANPRINT_MAX_FILE_MB` | `50` | 单个文件大小上限 |
| `LANPRINT_ACCESS_CODE` | 空 | 访问密码，**只在首次启动时生效**，之后请登录后台修改 |
| `LANPRINT_ACCESS_HINT` | 空 | 输入访问密码时显示的提示语，例如“密码同办公网密码” |
| `LANPRINT_ADMIN_PASSWORD` | 空 | 后台初始密码，留空则随机生成并写入日志；同样只在首次启动时生效 |
| `LANPRINT_OFFICE_TIMEOUT` | `180` | LibreOffice 转换 Office 文档的超时（秒） |

密码在 `/var/lib/lanprint/settings.json` 里只保存哈希。防火墙默认只放行默认路由所在网卡的网段，要扩大范围：

```bash
sudo LANPRINT_ALLOW_FROM=192.168.0.0/16 bash deploy/install.sh
```

## 管理后台

`http://<服务器IP>:18080/admin`，用**后台密码**登录。访问密码和后台密码是两个独立密码——知道办公网密码的人不应该都能改设置。

![管理后台](docs/screenshot-admin.png)

后台可以：修改访问密码、修改后台密码、删除单条打印记录、清空全部打印记录。上传的文件在提交打印后立即删除，后台里只有记录。

忘了后台密码：停止服务后删除 `/var/lib/lanprint/settings.json`，再启动服务，会生成新的初始密码（访问密码也会回到配置文件里的 `LANPRINT_ACCESS_CODE`）。

## 常见问题

**打印出来最后多一张空白页？**
Word 文档结尾常多一个空段落，转成 PDF 后正好是一张空白页。LanPrint 提交前会自动去掉文档末尾的空白页（只剩居中页脚页码的也算），状态里会写“已去掉末尾 N 页空白页”。中间的空白页不会动；末页只要有正文，哪怕只有一行，也会保留。

**能自动双面打印吗？**
不能，这类入门单功能机型没有双面器。需要双面时：先选“仅奇数页”打印，把纸翻面放回，再选“仅偶数页”。

**能打照片吗？**
不收图片，上传会被拒绝。需要打图片时先转成 PDF。

**打印机缺纸或关机时会怎样？**
队列的错误策略是 `retry-job`：任务每 30 秒重试、最多 5 次，队列不会停掉，其它任务照常处理。放好纸或开机后任务会继续。

**服务器 IP 变了怎么办？**
页面地址跟着变。建议在路由器上给这台机器绑定固定 IP。

## 运维

```bash
systemctl status lanprint              # 服务状态
journalctl -u lanprint -f              # 服务日志
lpstat -p -l                           # 打印机状态
lpstat -o                              # 排队中的任务
```

## 项目结构

```
LanPrint/
├── lanprint/
│   ├── __init__.py      # 应用工厂
│   ├── config.py        # 环境变量配置
│   ├── auth.py          # 密码哈希、会话、CSRF 防护
│   ├── printing.py      # 文件识别、空白页处理、CUPS 操作
│   ├── views.py         # 打印页与 JSON API
│   ├── admin.py         # 管理后台
│   ├── templates/       # 页面模板
│   └── static/          # 样式与脚本
├── deploy/
│   ├── install.sh       # 安装 / 升级脚本
│   ├── lanprint.service # systemd 单元
│   └── lanprint.env     # 配置模板
├── tests/               # pytest 测试（不需要真实打印机）
├── wsgi.py              # WSGI 入口
├── requirements.txt
└── requirements-dev.txt
```

## 开发

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

开发机不需要 pycups：与 CUPS 交互的逻辑由 `tests/conftest.py` 里的假模块覆盖。

## 卸载

```bash
sudo systemctl disable --now lanprint
sudo rm /etc/systemd/system/lanprint.service /etc/lanprint.env
sudo rm -rf /opt/lanprint /var/lib/lanprint
sudo userdel lanprint
sudo ufw delete allow from 192.168.1.0/24 to any port 18080 proto tcp
```

打印机驱动的卸载方法见[打印机驱动](#打印机驱动)。
