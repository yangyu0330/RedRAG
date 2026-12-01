#!/bin/sh
# Dedicated Ubuntu 24.04 ARM64 M5 host only. No AWS credentials or app secrets.
set -eu
test "$(id -u)" = 0
test -d /opt/redrag-m5-source/deploy/m5
test -f /var/lib/redrag-m5-guard/ready
systemctl is-active --quiet redrag-m5-egress.service
iptables -w -C OUTPUT -j REDRAG_M5_OUT
ip6tables -w -C OUTPUT -j REDRAG_M5_OUT
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io docker-compose-v2 iptables
systemctl enable --now docker
python3 /opt/redrag-m5-source/deploy/m5/prepare.py --directory /opt/redrag-m5 --origin "$2"
python3 /opt/redrag-m5-source/deploy/m5/host_guard.py install --directory /opt/redrag-m5 --deadline "$1"
docker build --network host --memory 600m --build-arg "REDRAG_RELEASE_SHA=$3" -f /opt/redrag-m5-source/deploy/m5/Dockerfile -t redrag-m5-app:local /opt/redrag-m5-source
printf '%s\n' 'Dedicated M5 host prepared; obtain the public IP certificate before starting ingress.'
