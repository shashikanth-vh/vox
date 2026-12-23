#!/usr/bin/env bash
# The host firewall for the public-record agents' "fetch" network (the fetcher, with its
# headless browser, and SearXNG — docker-compose.public-record.yml).
#
# Those containers open pages from the open web, and the browser runs those pages' code
# without Chromium's own sandbox. So the HOST decides what that network may reach:
#
#   allowed   the public internet; the other containers on the same network; DNS
#   refused   the cloud metadata service (169.254.169.254 — instance credentials),
#             every private range (the VPC and the other PRISM hosts in it, other Docker
#             networks), and the host itself
#
# Rules are tied to the network's bridge NAME (br-prfetch, pinned in the compose file),
# so they hold whatever subnet Docker gives it. Safe to run again: it rebuilds its own
# two chains and touches nothing else.
#
#   sudo ./public-record-firewall.sh apply | status | remove
#
# To keep it across reboots: install public-record-firewall.service (beside this file).
set -euo pipefail

BRIDGE="${PUBLIC_RECORD_BRIDGE:-br-prfetch}"
FWD=PRISM-FETCH          # container → elsewhere (hooked into DOCKER-USER)
INP=PRISM-FETCH-IN       # container → this host  (hooked into INPUT)
PRIVATE=(169.254.0.0/16 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10)

resolvers() {
  # The resolvers Docker forwards container DNS to (the host's upstreams, not the stub).
  local f
  for f in /run/systemd/resolve/resolv.conf /etc/resolv.conf; do
    [[ -r "$f" ]] && awk '/^nameserver/ && $2 !~ /^127\./ && $2 !~ /:/ {print $2}' "$f" && return 0
  done
}

unhook() {
  while iptables -D DOCKER-USER -i "$BRIDGE" -j "$FWD" 2>/dev/null; do :; done
  while iptables -D INPUT -i "$BRIDGE" -j "$INP" 2>/dev/null; do :; done
}

apply() {
  iptables -N DOCKER-USER 2>/dev/null || true   # Docker makes it; exist-ok before Docker is up
  iptables -N "$FWD" 2>/dev/null || true
  iptables -N "$INP" 2>/dev/null || true
  iptables -F "$FWD"
  iptables -F "$INP"

  iptables -A "$FWD" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  iptables -A "$FWD" -o "$BRIDGE" -j RETURN                      # its own network
  local ns
  for ns in $(resolvers); do
    iptables -A "$FWD" -d "$ns" -p udp --dport 53 -j RETURN
    iptables -A "$FWD" -d "$ns" -p tcp --dport 53 -j RETURN
  done
  local net
  for net in "${PRIVATE[@]}"; do
    iptables -A "$FWD" -d "$net" -j DROP
  done
  iptables -A "$FWD" -j RETURN

  iptables -A "$INP" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  iptables -A "$INP" -j DROP

  unhook
  iptables -I DOCKER-USER 1 -i "$BRIDGE" -j "$FWD"
  iptables -I INPUT 1 -i "$BRIDGE" -j "$INP"
  echo "public-record firewall applied on $BRIDGE (DNS allowed to: $(resolvers | tr '\n' ' '))"
}

case "${1:-status}" in
  apply)  apply ;;
  remove) unhook; iptables -F "$FWD" 2>/dev/null || true; iptables -X "$FWD" 2>/dev/null || true
          iptables -F "$INP" 2>/dev/null || true; iptables -X "$INP" 2>/dev/null || true
          echo "public-record firewall removed" ;;
  status) if iptables -C DOCKER-USER -i "$BRIDGE" -j "$FWD" 2>/dev/null \
             && iptables -C INPUT -i "$BRIDGE" -j "$INP" 2>/dev/null; then
            echo "applied on $BRIDGE"; iptables -S "$FWD"; iptables -S "$INP"
          else
            echo "NOT applied on $BRIDGE"; exit 1
          fi ;;
  *) echo "usage: $0 apply|status|remove" >&2; exit 2 ;;
esac
