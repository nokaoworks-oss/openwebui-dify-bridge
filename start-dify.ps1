# Dify 起動スクリプト（http://localhost）
# WSL は使われていないと自動停止するため、このウィンドウを開いている間 Ubuntu を起動したままにする
$dir = (wsl -d Ubuntu -e wslpath -a "$PSScriptRoot").Trim()
wsl -d Ubuntu -e bash "$dir/start-dify.sh"
