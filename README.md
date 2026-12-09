# LanPrint

**把一台只能插线的 USB 打印机，变成整个局域网都能用的网页打印机。**

办公室的打印机不支持 Wi-Fi、只能接电脑，LanPrint 跑在那台常开的 Linux 机器上，把 CUPS 包装成一个局域网网页：电脑、手机打开浏览器，上传文档就能打印——不用装驱动，不用配共享，也不用让打印机支持网络。

![打印页面](docs/screenshot.png)

<p align="center"><img src="docs/screenshot-mobile.png" width="300" alt="手机上的打印页面"></p>

## 功能

- **浏览器直接用**：电脑、手机都行，不需要安装任何软件或驱动
- **文档直传**：PDF、Word、Excel、PPT；Office 文档自动经 LibreOffice 转成 PDF，图片、纯文本和 PostScript 不收（请先转成 PDF）
- **像打印对话框一样的界面**：左边是打印设置，右边一次显示一张纸，可以前后翻页、输入页码跳转、点开放大；手机上左右滑动翻页
- **打印前预览**：按当前设置（页码、奇偶页、拼版、方向、缩放、边框）自己排好版再生成每一张纸，预览里看到的就是交给打印机的那份文件
- **不用等预览**：Office 文档转成 PDF 要几秒到几十秒，这段时间画布上直接写着“不用等预览出来就能打印”，还有一个“直接打印”按钮；点了之后转换一结束自动提交，等待期间可以取消
- **一次提交多个文件**：一次选几个文件就排成标签页，各自预览，点一次“打印”全部提交
- **打印选项**：份数、页码范围、奇数页 / 偶数页（手动双面）、逆序打印、一张纸打几页（2/4/6/9 合一，含页面顺序和边框）、纸张方向、缩放
- **自动去掉末尾空白页**：Word 文档结尾常多出一张空白页，提交前自动检测并去掉
- **Word 排版核对**：转换后的页数和文档保存时记下的页数对不上时提醒用户，常见原因是服务器缺字体，见[字体](#字体)
- **访问密码**：进入打印页需要密码，提示语可自定义（例如“密码同办公网密码”）
- **打印任务**：提交后在画布上显示排队中 / 打印中 / 已完成，没打完的可以直接取消；页面底部的任务列表平时收着，点开能看最近的记录（点开一次会记住）
- **管理后台**：修改访问密码、修改后台密码、删除或清空打印记录
- **低权限运行**：独立系统用户 + systemd 沙箱，开机自启

## 工作原理

```
浏览器（局域网内任意设备）
   │  http://<服务器IP>:18080   上传文档
   ▼
LanPrint（Flask + waitress，systemd 服务，低权限用户 lanprint）
   │  识别文件：PDF 直接交给 CUPS；Office 先用 LibreOffice 转成 PDF（需要字体，见「字体」）
   │  提交前去掉文档末尾的空白页；Word 转换后的页数和保存时对不上则提醒
   │  按设置自己排版（选页、纸张方向、每张多页、边框、缩放），预览和打印用的是同一份 PDF
   ▼
CUPS 队列 ── 过滤器链 ── HP ULD 驱动（rastertospl）── USB ── HP Laser 105a
```

## 环境要求

| 组件 | 说明 |
|---|---|
| Linux + CUPS | 已在 Ubuntu 24.04 验证 |
| Python 3.10+ | 运行 LanPrint |
| `python3-cups` | pycups，操作 CUPS 队列 |
| `poppler-utils` | 检查空白页和生成预览时渲染 PDF（`pdftoppm`） |
| LibreOffice | 可选，打印 Office 文档需要 |
| 中文字体 | 可选，打印 Word 文档强烈建议安装，见[字体](#字体) |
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

## 字体

服务器上没有 Word，Office 文档是 LibreOffice 重新排版之后再交给打印机的，**排版结果取决于服务器上有没有文档用到的字体**。文档指定了而服务器上没有的字体会被换成别的字体，行高、字宽一变，版面就会走样：一页的表格变成两页、固定行高的单元格内容显示不全、`□` `☑` 这类符号消失。

把文档里常用的字体从一台中文 Windows 电脑复制到服务器上即可：

| 字体 | 文件 | 在 Windows 上的位置 |
|---|---|---|
| 仿宋、楷体、黑体、宋体、微软雅黑 | `simfang.ttf` `simkai.ttf` `simhei.ttf` `simsun.ttc` `msyh.ttc` | `C:\Windows\Fonts` |
| Wingdings（Word 里“插入 → 符号”打的勾选框 `□` `☑`） | `wingding.ttf` | `C:\Windows\Fonts` |
| 华文中宋 | `STZHONGS.TTF` | 随 Microsoft Office 安装，在 `C:\Program Files\Microsoft Office\root\vfs\Fonts\private` |

字体文件放到服务器上的任意目录，然后执行：

```bash
sudo bash deploy/install-fonts.sh /path/to/fonts
```

也可以把字体文件放进项目的 `fonts/` 目录再执行 `sudo bash deploy/install.sh`，会一并安装。字体装在 `/usr/local/share/fonts/lanprint/`，同时装上一份字体别名配置（`deploy/fonts-aliases.conf`），把 Linux 上通常没有的公文字体对应到最接近的字体：

| 文档里的字体 | 对应到 |
|---|---|
| 仿宋_GB2312、方正仿宋简体 | 仿宋 |
| 楷体_GB2312、方正楷体简体 | 楷体 |
| 方正小标宋简体 | 华文中宋，没有时用宋体 |
| 方正黑体简体 | 黑体 |

装好后可以用 `fc-match "仿宋_GB2312"` 查看某个字体实际对应到哪个文件。

文档用到上表以外的字体时：字体名和字体文件自带的名字一致（如华文仿宋、华文楷体），把文件一起复制过去就能用；文档里写的是老名字或方正字体的名字，则需要在 `deploy/fonts-aliases.conf` 里加一条对应关系，写法和现有条目相同：

```xml
<alias binding="same"><family>文档里的字体名</family><prefer><family>服务器上的字体名</family></prefer></alias>
```

装了字体也不保证和 Word 完全一致。上传 `.docx` 时 LanPrint 会把转换后的页数和文档保存时记下的页数比较，对不上就在提交状态里提醒“排版可能有出入，建议转成 PDF 后再上传”。要求完全保真时，在电脑上另存为 PDF 再上传，PDF 不会重新排版。

字体文件有版权，不随项目分发；`fonts/` 目录已加入 `.gitignore`。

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

后台可以：修改访问密码、修改后台密码、删除单条打印记录、清空全部打印记录。预览用的文件在服务器上最多保留 1 小时，打印成功或在页面上换文件时立即删除；后台里只有记录。

忘了后台密码：停止服务后删除 `/var/lib/lanprint/settings.json`，再启动服务，会生成新的初始密码（访问密码也会回到配置文件里的 `LANPRINT_ACCESS_CODE`）。

## 常见问题

**打印出来最后多一张空白页？**
Word 文档结尾常多一个空段落，转成 PDF 后正好是一张空白页。LanPrint 提交前会自动去掉文档末尾的空白页（只剩居中页脚页码的也算），状态里会写“已去掉末尾 N 页空白页”。中间的空白页不会动；末页只要有正文，哪怕只有一行，也会保留。

**Word 文档打出来和电脑上不一样：多出一页、表格显示不全、勾选框没了？**
服务器上缺文档用到的字体，转换时被替换成了别的字体。按[字体](#字体)一节把字体装上。拿不准时在电脑上另存为 PDF 再上传。

**能自动双面打印吗？**
不能，这类入门单功能机型没有双面器。需要双面时：在网页上选“奇数页”打印，把纸翻面放回，再选“偶数页”。

**Office 文档转得慢，几十页的 PPT 要二十多秒？**
转换是 LibreOffice 在服务器上现算的，页数多、阴影效果和图片多的 PPT 最费时间。打印不用等它：画布上写着“不用等预览出来就能打印”，点画布里的“直接打印”或右下角的“打印”都行，转换一结束自动提交，预览图之后照常出来；等待时显示“转换完就自动打印”，这期间可以点“取消打印”。完全不想等，就在电脑上另存为 PDF 再上传。每份文档转换用了几秒记在服务日志里（`journalctl -u lanprint`）。

**打印机拔掉 USB 线后，网页还显示在线？**
打印队列是配置，拔了线 CUPS 照样显示“空闲”。LanPrint 每次刷新时会看一眼 USB 总线上有没有打印机，没有就显示“未连接”，打印按钮也会禁用，插回线上一分钟内自动恢复。

**重启服务器后网页打不开？**
服务已经设成开机自启。如果系统因为别的原因在开机时进了紧急模式（比如 `/etc/fstab` 里有一块挂不上的盘，`systemctl is-system-running` 显示 `maintenance`），打印服务不会被拉起，这时执行 `sudo systemctl start lanprint` 就能恢复，根治办法是修好那条挂载（给 fstab 里不关键的盘加 `nofail`）。

**打印机支持哪些纸、能打彩色吗？**
只有 A4 纸，只能黑白打印。网页上的纸张方向只影响排版（纵向 / 横向），不会换纸型。

**预览怎么翻页？**
用预览下方的 ‹ › 按钮，或者在页码框里输入页码回车；键盘上按 ← → 翻页，Home / End 跳到第一张、最后一张。点纸张可以放大，放大后用同样的键翻页；手机在预览区左右滑动。

**页码、奇偶页、一张纸打几页是怎么算的？**
页码按文档的页数填，范围和单页可以混着写（`1-3,5`），留空就是全部。奇偶页按页面的页码算：选“奇数页”就是第 1、3、5… 页。选中的页再按“一张纸打几页”排到纸上，页面顺序决定从哪一格开始填，边框可以加在每页外面。预览就是按这些设置排好的每一张纸；填的页码在文档里一页都没有时，会提示“没有可打印的页”，不会提交任务。

**为什么 .txt、.md、.ps 不能上传？**
纯文本没有预览，打出来是整页等宽字体，排版也不受控制；PostScript（.ps / .eps）一般来自 LaTeX 或设计软件，服务器事先算不出页数，同样没有预览。这两类都请在电脑上转成 PDF 再上传。

**横向和每张多页是怎么排的？**
“横向”按 A4 横纸排版，内容正立、占满横向的纸；打印机只能竖着进纸，所以出纸后要把纸转 90°，预览里显示的就是转过来之后的样子，翻页器旁边会提示。每张多页按行列排：2 页上下、4 页 2×2、6 页 3 行 2 列、9 页 3×3，“页面顺序”决定从哪一格开始填。页面比例和格子差得多时（比如横版发票放进 2×2 的格子）内容会自动转 90°，同样会在预览里提示。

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
│   ├── install.sh         # 安装 / 升级脚本
│   ├── install-fonts.sh   # 安装字体，见「字体」
│   ├── fonts-aliases.conf # 公文字体对应到哪些字体
│   ├── lanprint.service   # systemd 单元
│   └── lanprint.env       # 配置模板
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

连同字体一起删除：

```bash
sudo rm -rf /usr/local/share/fonts/lanprint /etc/fonts/conf.d/99-lanprint-fonts.conf
sudo fc-cache -f
```

打印机驱动的卸载方法见[打印机驱动](#打印机驱动)。
