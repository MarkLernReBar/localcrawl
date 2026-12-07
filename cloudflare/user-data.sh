#!/bin/bash
set -euxo pipefail

APP_DIR=/opt/localcrawl

# ---------- Install Python 3.11+ ----------
dnf install -y python3 python3-pip python3-devel gcc

# ---------- Install Playwright system dependencies ----------
dnf install -y alsa-lib atk cups-libs gtk3 libdrm libXcomposite libXdamage libXrandr mesa-libgbm pango nss

# ---------- Create app directory ----------
mkdir -p $APP_DIR
chown ec2-user:ec2-user $APP_DIR

# ---------- Install Playwright browsers ----------
sudo -u ec2-user python3 -m pip install --user playwright
sudo -u ec2-user python3 -m playwright install chromium
sudo -u ec2-user python3 -m playwright install-deps

# ---------- Create systemd service ----------
cat > /etc/systemd/system/localcrawl.service << 'UNIT'
[Unit]
Description=LocalCrawl API Server
After=network.target

[Service]
Type=simple
User=ec2-user
WorkingDirectory=/opt/localcrawl
EnvironmentFile=/opt/localcrawl/.env
ExecStart=/opt/localcrawl/.venv/bin/localcrawl serve --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable localcrawl

echo "[boot] LocalCrawl base setup complete" >> /var/log/localcrawl-boot.log
