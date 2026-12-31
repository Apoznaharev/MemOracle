#!/bin/bash
# Install the reviewed host files on the existing Fornex deployment.
set -eu
cd /opt/memoracle
test -f .env
test -f data/oracle.sqlite3
test -d data/memes
install -d -m 0700 control
cp -n compose.yaml control/pre-release-compose.yaml
install -m 0600 stage4/deploy/service.py control/service.py
install -m 0600 stage4/src/Dockerfile control/Dockerfile
python3 -m py_compile control/service.py
docker tag "$(docker inspect -f '{{.Image}}' memoracle-bot-1)" memoracle:production
install -m 0600 stage4/compose.yaml compose.yaml
docker compose config -q
install -m 0644 stage4/deploy/memoracle@.service stage4/deploy/memoracle-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now memoracle-release.timer memoracle-watch.timer
systemctl list-timers --all 'memoracle*'
