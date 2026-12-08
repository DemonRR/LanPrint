#!/usr/bin/env bash
# LanPrint 安装/升级脚本。在项目目录下以 root 运行：sudo bash deploy/install.sh
set -euo pipefail

APP_DIR=/opt/lanprint
STATE_DIR=/var/lib/lanprint
ENV_FILE=/etc/lanprint.env
UNIT_FILE=/etc/systemd/system/lanprint.service
SRC_DIR=$(cd "$(dirname "$0")/.." && pwd)

[[ $EUID -eq 0 ]] || { echo "请用 root 运行：sudo bash deploy/install.sh" >&2; exit 1; }

python3 -c 'import cups' 2>/dev/null || apt-get install -y python3-cups
python3 -c 'import venv, ensurepip' 2>/dev/null || apt-get install -y python3-venv
command -v rsync >/dev/null || apt-get install -y rsync
command -v pdftoppm >/dev/null || apt-get install -y poppler-utils   # 检查末尾空白页要用

id lanprint >/dev/null 2>&1 || useradd --system --user-group --home-dir "$STATE_DIR" --no-create-home --shell /usr/sbin/nologin lanprint

install -d -m 755 "$APP_DIR"
# 状态目录同时是服务的 HOME，LibreOffice 转换时要往里面写配置和缓存
install -d -o lanprint -g lanprint -m 750 "$STATE_DIR" "$STATE_DIR/spool"

# 同步代码，保留已经装好的虚拟环境；fonts/ 目录只用来存放待安装的字体，不用装进应用目录
rsync -rlpt --delete --exclude .venv --exclude .git --exclude __pycache__ --exclude .pytest_cache --exclude spool --exclude fonts "$SRC_DIR/" "$APP_DIR/"
chown -R root:root "$APP_DIR"
chmod -R go-w "$APP_DIR"

[[ -x "$APP_DIR/.venv/bin/python" ]] || python3 -m venv --system-site-packages "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# 放进 fonts/ 目录的字体（不入库）一并安装，见 README「字体」
shopt -s nullglob nocaseglob
font_files=("$SRC_DIR"/fonts/*.ttf "$SRC_DIR"/fonts/*.ttc "$SRC_DIR"/fonts/*.otf)
shopt -u nullglob nocaseglob
if ((${#font_files[@]})); then
  bash "$SRC_DIR/deploy/install-fonts.sh" "$SRC_DIR/fonts"
fi

[[ -f "$ENV_FILE" ]] || install -m 600 "$SRC_DIR/deploy/lanprint.env" "$ENV_FILE"
chmod 600 "$ENV_FILE"  # 里面有访问密码
install -m 644 "$SRC_DIR/deploy/lanprint.service" "$UNIT_FILE"

# 预览“实际出纸的样子”要用 CUPS 的过滤器，它需要读队列的 PPD；
# /etc/cups/ppd 下的文件是 0600 root:lp，服务用户读不到，复制一份到状态目录
printer=$(sed -n 's/^LANPRINT_PRINTER=//p' "$ENV_FILE" | tail -1)
printer=${printer:-$(lpstat -d 2>/dev/null | sed 's/^[^:]*: //')}
if [[ -n "$printer" && -f "/etc/cups/ppd/${printer}.ppd" ]]; then
  install -o lanprint -g lanprint -m 644 "/etc/cups/ppd/${printer}.ppd" "$STATE_DIR/queue.ppd"
else
  rm -f "$STATE_DIR/queue.ppd"
fi

# 监听端口只对指定网段开放；默认取默认路由所在网卡的网段
port=$(sed -n 's/^LANPRINT_PORT=//p' "$ENV_FILE" | tail -1)
port=${port:-18080}
iface=$(ip -4 route show default | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }')
cidr=$(ip -4 -o addr show dev "$iface" | awk '{ print $4; exit }')
allow_from=${LANPRINT_ALLOW_FROM:-$(python3 -c 'import ipaddress, sys; print(ipaddress.ip_network(sys.argv[1], strict=False))' "$cidr")}

if LC_ALL=C ufw status 2>/dev/null | head -n 1 | grep -q 'Status: active'; then
  # 端口改过以后，把旧端口上的 LanPrint 规则撤掉
  while read -r subnet old_port; do
    ufw --force delete allow from "$subnet" to any port "$old_port" proto tcp
  done < <(LC_ALL=C ufw show added 2>/dev/null \
    | sed -nE "s/^ufw allow (proto tcp )?from ([^ ]+) to any port ([0-9]+)( proto tcp)? comment 'LanPrint'$/\2 \3/p" \
    | awk -v current="$port" '$2 != current')
  if ! LC_ALL=C ufw show added 2>/dev/null | grep -q "port ${port} comment 'LanPrint'"; then
    ufw allow proto tcp from "$allow_from" to any port "$port" comment 'LanPrint'
  fi
fi

systemctl daemon-reload
systemctl enable --now lanprint >/dev/null
systemctl restart lanprint

echo
echo "LanPrint 已启动：http://<本机IP>:${port}/   （允许访问的网段：${allow_from}）"
command -v soffice >/dev/null \
  || echo "提示：没有安装 LibreOffice，Office 文档无法转换。安装：apt-get install -y libreoffice-writer libreoffice-calc libreoffice-impress"
fc-list :lang=zh family | grep -qi "FangSong" \
  || echo "提示：没有安装仿宋等中文字体，Word 文档转换后的排版可能和电脑上不一致，见 README「字体」。"
systemctl --no-pager --lines=0 status lanprint | head -n 6
