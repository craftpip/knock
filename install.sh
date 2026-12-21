#!/bin/sh
# Install or update Knock here as a user service. Keeps config and signed-in browsers.
set -eu
DIR=$(cd "$(dirname "$0")" && pwd)
mkdir -p ~/.config/knock ~/.config/systemd/user ~/.local/bin
chmod 700 ~/.config/knock
[ -f ~/.config/knock/config.json ] || install -m 600 "$DIR/config.example.json" ~/.config/knock/config.json
sed "s|@DIR@|$DIR|g" "$DIR/systemd/knock.service" > ~/.config/systemd/user/knock.service
ln -sf "$DIR/knock.py" ~/.local/bin/knock
systemctl --user daemon-reload
systemctl --user enable -q knock
systemctl --user restart knock
sleep 1
systemctl --user is-active knock
"$DIR/knock.py" setup --first   # says nothing once a messenger is set up
