#!/usr/bin/env bash
# One-time server setup for a fresh Hetzner Ubuntu 24.04 server.
# Run as root: bash scripts/setup_server.sh

set -euo pipefail

echo "==> Updating system"
apt-get update -qq && apt-get upgrade -y -qq

echo "==> Installing Docker"
curl -fsSL https://get.docker.com | sh
systemctl enable docker
systemctl start docker

echo "==> Installing Docker Compose plugin"
apt-get install -y -qq docker-compose-plugin

echo "==> Creating deploy user"
id -u deploy &>/dev/null || useradd -m -s /bin/bash deploy
usermod -aG docker deploy
mkdir -p /home/deploy/.ssh
# Copy root's authorized_keys so your SSH key works for deploy user too
cp /root/.ssh/authorized_keys /home/deploy/.ssh/ 2>/dev/null || true
chown -R deploy:deploy /home/deploy/.ssh
chmod 700 /home/deploy/.ssh
chmod 600 /home/deploy/.ssh/authorized_keys

echo "==> Cloning repository"
# Replace with your actual repo URL
REPO_URL="${REPO_URL:-https://github.com/palagina/tech_interview_coach_bot.git}"
APP_DIR=/home/deploy/interview-bot
if [ ! -d "$APP_DIR" ]; then
  GIT_TERMINAL_PROMPT=0 git clone "$REPO_URL" "$APP_DIR"
  chown -R deploy:deploy "$APP_DIR"
fi

echo "==> Creating .env (fill in secrets after this script)"
if [ ! -f "$APP_DIR/.env" ]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  echo ""
  echo "⚠️  Edit $APP_DIR/.env and add BOT_TOKEN, OPENAI_API_KEY, ADMIN_PASSWORD"
fi

echo "==> Configuring firewall"
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo ""
echo "✅ Server setup complete!"
echo ""
echo "Next steps:"
echo "  1. Edit /home/deploy/interview-bot/.env"
echo "  2. Edit /home/deploy/interview-bot/nginx.conf — replace YOUR_DOMAIN_HERE"
echo "  3. Run: cd /home/deploy/interview-bot && docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d"
echo "  4. Get SSL cert: docker compose run --rm certbot certonly --webroot -w /var/www/certbot -d YOUR_DOMAIN"
echo "  5. Restart nginx: docker compose restart nginx"
