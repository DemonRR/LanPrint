#!/usr/bin/env bash
# 安装转换 Office 文档需要的字体。用法：sudo bash deploy/install-fonts.sh <放字体文件的目录>
# 字体文件（.ttf/.ttc/.otf）从一台中文 Windows 电脑复制过来，清单见 README「字体」。
set -euo pipefail

SRC_DIR=${1:?用法：sudo bash deploy/install-fonts.sh <字体文件目录>}
FONT_DIR=/usr/local/share/fonts/lanprint
ALIAS_CONF=/etc/fonts/conf.d/99-lanprint-fonts.conf
HERE=$(cd "$(dirname "$0")" && pwd)

[[ $EUID -eq 0 ]] || { echo "请用 root 运行：sudo bash deploy/install-fonts.sh <字体文件目录>" >&2; exit 1; }
[[ -d "$SRC_DIR" ]] || { echo "找不到目录：$SRC_DIR" >&2; exit 1; }

shopt -s nullglob nocaseglob
files=("$SRC_DIR"/*.ttf "$SRC_DIR"/*.ttc "$SRC_DIR"/*.otf)
((${#files[@]})) || { echo "目录里没有字体文件（.ttf / .ttc / .otf）：$SRC_DIR" >&2; exit 1; }

install -d -m 755 "$FONT_DIR"
install -m 644 "${files[@]}" "$FONT_DIR/"
install -m 644 "$HERE/fonts-aliases.conf" "$ALIAS_CONF"
fc-cache -f >/dev/null

# LibreOffice 每次启动都会重新认字体，清掉它的配置目录，避免沿用旧信息
rm -rf /var/lib/lanprint/spool/lo-profile

echo "已安装 ${#files[@]} 个字体文件到 $FONT_DIR"
echo "公文常用字体现在的对应关系："
for name in "仿宋_GB2312" "楷体_GB2312" "方正小标宋简体" "Wingdings"; do
  printf '  %s\n    -> %s\n' "$name" "$(fc-match "$name" family)"
done
