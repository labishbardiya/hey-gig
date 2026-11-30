#!/bin/sh
# Create TLS material for a LAN companion build. Existing CA trust is preserved.
set -eu
umask 077

if [ "$#" -gt 1 ]; then
    printf '%s\n' 'Usage: tablet/setup-wifi.sh [backend-hostname]' >&2
    exit 2
fi
if [ "$#" -eq 1 ]; then
    host=$1
else
    host="$(scutil --get LocalHostName).local"
fi
host=$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')
case "$host" in
    ''|*[!a-z0-9.-]*)
        printf '%s\n' 'Choose a DNS hostname or an IPv4 address.' >&2
        exit 2
        ;;
esac
if ! printf '%s\n' "$host" | LC_ALL=C grep -Eq '^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$'; then
    printf '%s\n' 'Choose a DNS hostname or an IPv4 address.' >&2
    exit 2
fi

tls_dir=${GIG_TABLET_TLS_DIR:-"$HOME/.local/share/hey-gig/tablet-tls"}
mkdir -p "$tls_dir"
work=$(mktemp -d "$tls_dir/.setup.XXXXXX")
trap 'rm -rf "$work"' EXIT
if [ -f "$tls_dir/ca.pem" ] || [ -f "$tls_dir/ca.key" ]; then
    if [ ! -f "$tls_dir/ca.pem" ] || [ ! -f "$tls_dir/ca.key" ]; then
        printf '%s\n' 'The existing CA certificate and its key must both be present.' >&2
        exit 2
    fi
else
    cat > "$work/ca.ext" <<'EOF'
[req]
distinguished_name = name
[ name ]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
EOF
    openssl req -new -x509 -nodes -newkey rsa:3072 -sha256 -days 1825 \
        -subj '/CN=Hey GIG local CA' -config "$work/ca.ext" -extensions ca \
        -keyout "$work/ca.key" -out "$work/ca.pem"
    mv "$work/ca.key" "$tls_dir/ca.key"
    mv "$work/ca.pem" "$tls_dir/ca.pem"
fi

alt="DNS:$host"
if printf '%s\n' "$host" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$'; then
    alt="IP:$host"
fi
if [ -n "${GIG_TABLET_DNS_ALIAS:-}" ]; then
    alias=$(printf '%s' "$GIG_TABLET_DNS_ALIAS" | tr '[:upper:]' '[:lower:]')
    if ! printf '%s\n' "$alias" | LC_ALL=C grep -Eq '^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$'; then
        printf '%s\n' 'Choose a DNS name for GIG_TABLET_DNS_ALIAS.' >&2
        exit 2
    fi
    alt="$alt,DNS:$alias"
fi
cat > "$work/leaf.ext" <<EOF
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = $alt
EOF
if [ -f "$tls_dir/leaf.key" ]; then
    cp "$tls_dir/leaf.key" "$work/leaf.key"
else
    openssl genrsa -out "$work/leaf.key" 2048
fi
openssl req -new -sha256 -key "$work/leaf.key" -subj "/CN=$host" -out "$work/leaf.csr"
openssl x509 -req -sha256 -days 365 -in "$work/leaf.csr" \
    -CA "$tls_dir/ca.pem" -CAkey "$tls_dir/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
    -extfile "$work/leaf.ext" -out "$work/leaf.pem"
openssl verify -CAfile "$tls_dir/ca.pem" "$work/leaf.pem"
printf '%s\n' "$host" > "$work/host"
for file in host leaf.key leaf.csr leaf.ext leaf.pem; do
    mv "$work/$file" "$tls_dir/$file"
done
printf 'Wi-Fi origin: https://%s:%s\n' "$host" "${GIG_TABLET_PORT:-18766}"
printf 'Public certificate: %s/ca.pem\n' "$tls_dir"
