#!/bin/bash
# WSL の Ubuntu 内で Dify を起動し、このプロセスが生きている間 Ubuntu を停止させない
cd ~/dify/docker || exit 1
docker compose up -d
echo "Dify: http://localhost  (このウィンドウを閉じると Ubuntu ごと Dify も停止します)"
exec sleep infinity
