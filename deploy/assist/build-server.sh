#!/bin/sh
# 仅在锁定的 Alpine 临时构建容器中运行。见 README.md 的断网挂载约定。
set -eu
export XMAKE_ROOT=y XMAKE_GLOBALDIR=/xmake-cache
cd /offline
sha256sum -c /si/server-inputs.lock
# Alpine 自带的 samurai 不支持此构建所用的 ninja -C 参数顺序。
apk --no-network del ninja samurai
mkdir -p /xmake-cache/.xmake/repositories/xmake-repo /pkg-downloads
tar xf source/repo.tar -C /xmake-cache/.xmake/repositories/xmake-repo
while read -r hash archive; do
    case "$archive" in packages/*) cp "$archive" /pkg-downloads/ ;; esac
done < /si/server-inputs.lock
cp /pkg-downloads/openssl3-3.3.2.zip /pkg-downloads/openssl-3.3.2.zip
git clone --quiet --no-local --no-checkout /upstream /work/src
cd /work/src
git checkout -q --detach eb23af9d8d4a358a4befd5005108dc42de3e18a6
git rev-parse HEAD
xmake g --network=private --pkg_searchdirs=/pkg-downloads
xmake f -c -m release --ldflags=-static -y
xmake b -j6 crossdesk_server
binary=build/linux/x86_64/release/crossdesk_server
file "$binary"
for t in signal_negotiation_test turn_credentials_test presence_manager_test transmission_manager_test; do
    xmake b -j4 "$t"
    xmake r "$t"
    echo "$t OK"
done
cp "$binary" /out/crossdesk-server-linux-amd64
sha256sum /out/crossdesk-server-linux-amd64
