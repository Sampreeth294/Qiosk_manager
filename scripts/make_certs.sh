#!/usr/bin/env bash
# Private-cloud TLS for A1's edge Nginx (what mkcert does, with plain openssl).
#
#   certs/ca/qiosk-ca.key   CA private key  (secret, chmod 600, never copy it anywhere)
#   certs/qiosk-ca.pem      CA certificate  (public: copy to A2 as a2/certs/qiosk-ca.pem)
#   certs/edge.key|.pem     server key + certificate used by the "edge" container
#
# The CA is created once (10 years). Re-running only re-issues the server
# certificate, so A2's copy of the CA stays valid. Re-run after Tailscale is up
# so the certificate also covers A1's Tailscale IP:
#   ./scripts/make_certs.sh            (adds LAN + Tailscale IPs automatically)
#   ./scripts/make_certs.sh 100.1.2.3  (extra IPs or DNS names)
# then:  docker compose restart edge
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p certs/ca

if [ ! -f certs/ca/qiosk-ca.key ]; then
  openssl req -x509 -newkey rsa:3072 -sha256 -days 3650 -nodes \
    -keyout certs/ca/qiosk-ca.key -out certs/qiosk-ca.pem \
    -subj "/O=Qiosk private cloud/CN=Qiosk A1 private CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
  echo "created CA: certs/qiosk-ca.pem"
fi

# Names the certificate is valid for.
sans="DNS:localhost,DNS:edge,DNS:$(hostname),IP:127.0.0.1"
for ip in $(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1); do
  case "$ip" in 172.*|192.168.49.*|192.168.67.*) continue;; esac   # skip Docker/minikube bridges
  sans="$sans,IP:$ip"
done
if command -v tailscale >/dev/null && ts="$(tailscale ip -4 2>/dev/null | head -1)" && [ -n "$ts" ]; then
  case ",$sans," in *",IP:$ts,"*) ;; *) sans="$sans,IP:$ts";; esac
  name="$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)"
  [ -n "$name" ] && sans="$sans,DNS:$name"
fi
for extra in "$@"; do
  if [[ "$extra" =~ ^[0-9.]+$ ]]; then sans="$sans,IP:$extra"; else sans="$sans,DNS:$extra"; fi
done

openssl req -newkey rsa:2048 -nodes -keyout certs/edge.key -out certs/edge.csr \
  -subj "/O=Qiosk private cloud/CN=qiosk-a1" 2>/dev/null
openssl x509 -req -in certs/edge.csr -CA certs/qiosk-ca.pem -CAkey certs/ca/qiosk-ca.key \
  -CAcreateserial -CAserial certs/ca/qiosk-ca.srl -days 825 -sha256 -out certs/edge.pem \
  -extfile <(printf 'subjectAltName=%s\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' "$sans") 2>/dev/null
rm -f certs/edge.csr
# Public files must be readable inside the containers; keys stay private.
chmod 644 certs/qiosk-ca.pem certs/edge.pem
chmod 600 certs/edge.key certs/ca/qiosk-ca.key
echo "issued certs/edge.pem for: $sans"
