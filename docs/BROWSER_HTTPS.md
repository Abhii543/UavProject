# Browser HTTPS setup and renewal

The website uses a browser-only CA. The gateway uses a separate TLS 1.3 mTLS CA. Keep all CA and server keys in the private Ubuntu runtime. For Windows, transfer only the public browser CA (ca.pem) and its signed revocation list (browser-ca.crl).

## Trust a portable runtime

The portable setup commands create the public CA and signed CRL and print their paths and SHA-256 file hashes. Each lab has its own browser CA. Compare the hashes before import. Use the certificate manager for the browser and account that will open the GCS.

On native Windows, choose the browser PKI directory printed by setup. When the backend runs under WSL, translate that Linux directory with `wslpath -w` in Ubuntu and paste the result. Import only the two public files. The following commands change the certificate stores for the current Windows account. Run them after verifying the hashes and approving local trust.

```powershell
$pki = Read-Host 'Path to the browser-pki directory printed by setup'
$ca = Join-Path $pki 'ca.pem'
$crl = Join-Path $pki 'browser-ca.crl'
Get-FileHash -Algorithm SHA256 -LiteralPath $ca,$crl
# Compare the hashes to setup output before running the two import commands.
certutil.exe -user -addstore Root $ca
certutil.exe -user -addstore CA $crl
curl.exe --fail --silent --show-error --output NUL https://127.0.0.1:8443/
```

On Ubuntu, import the checked public CA into your browser's certificate authorities and use your browser's approved local revocation-list procedure where required. The command-line verification below checks the enrolled CA and CRL without changing your machine's trust configuration. Run it after startup.

```bash
read -r -p 'Path to the browser-pki directory printed by setup: ' pki
sha256sum "$pki/ca.pem" "$pki/browser-ca.crl"
openssl crl -inform DER -in "$pki/browser-ca.crl" -CAfile "$pki/ca.pem" -verify -noout
curl --fail --silent --show-error --output /dev/null --cacert "$pki/ca.pem" \
  --crlfile <(openssl crl -inform DER -in "$pki/browser-ca.crl") https://127.0.0.1:8443/
```

## One-time Windows trust and revocation setup

In Ubuntu, identify the public files and their checksums.

```bash
state="${SENTINEL_RUNTIME_DIR:-$HOME/.local/state/sentinel-uav/handover-signed}"
pki="$state/browser-pki"
wslpath -w "$pki"
openssl x509 -in "$pki/ca.pem" -noout -subject -dates -fingerprint -sha256
openssl x509 -in "$pki/browser.pem" -noout -dates -ext subjectAltName
sha256sum "$pki/ca.pem"
```

If browser-ca.crl is absent on a newly provisioned browser CA that has issued only its first, unrevoked leaf, initialize its revocation list once from the application checkout. For a CA with an existing list, retain its revocation entries and publish a signed replacement when those entries change.

```bash
umask 077
uv run --locked python - "$pki" <<'PY'
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey

pki = Path(sys.argv[1])
ca = x509.load_pem_x509_certificate((pki / "ca.pem").read_bytes())
key = serialization.load_pem_private_key((pki / "ca.key").read_bytes(), None)
now = datetime.now(UTC)
if (
    not isinstance(key, EllipticCurvePrivateKey)
    or key.public_key() != ca.public_key()
    or not ca.extensions.get_extension_for_class(x509.KeyUsage).value.crl_sign
    or not ca.not_valid_before_utc <= now < ca.not_valid_after_utc
):
    raise SystemExit("Expected a valid browser CA and its matching CRL signing key")
crl = (
    x509.CertificateRevocationListBuilder()
    .issuer_name(ca.subject)
    .last_update(max(now - timedelta(minutes=5), ca.not_valid_before_utc))
    .next_update(ca.not_valid_after_utc)
    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
    .add_extension(x509.CRLNumber(1), False)
    .sign(key, hashes.SHA256())
)
with (pki / "browser-ca.crl").open("xb") as target:
    target.write(crl.public_bytes(serialization.Encoding.DER))
PY
```

Verify the list and leaf before importing. Record the two public file hashes from Ubuntu.

```bash
openssl crl -inform DER -in "$pki/browser-ca.crl" -CAfile "$pki/ca.pem" -verify -noout -nextupdate
openssl verify -CAfile "$pki/ca.pem" -crl_check \
  -CRLfile <(openssl crl -inform DER -in "$pki/browser-ca.crl") \
  -purpose sslserver -verify_ip 127.0.0.1 "$pki/browser.pem"
sha256sum "$pki/ca.pem" "$pki/browser-ca.crl"
```

In Windows PowerShell, paste the path shown by wslpath. Compare these file hashes with the Ubuntu output before importing either file. Use the current Windows account that runs Edge.

```powershell
$pki = Read-Host 'Paste the Windows path to the public browser-pki folder'
$ca = Join-Path $pki 'ca.pem'
$crl = Join-Path $pki 'browser-ca.crl'
Get-FileHash -Algorithm SHA256 -LiteralPath $ca,$crl
```

Run the following once after verifying the hashes. If the browser CA is already installed for your Windows account, skip the Root command. If strict Windows curl already verifies the site, the CRL is already available to the Windows client.

```powershell
certutil.exe -user -addstore Root $ca
certutil.exe -user -addstore CA $crl
curl.exe --fail --silent --show-error --output NUL https://127.0.0.1:8443/
```

The CRL supplies revocation evidence to Schannel. It does not add a trust anchor. Its validity extends to the browser CA expiration. Use normal Edge at [the GCS](https://127.0.0.1:8443/). The certificate covers localhost and 127.0.0.1. The hostname and IP have separate browser cookies, so use the same URL throughout the demonstration.

## Troubleshoot

- If a connection fails before TLS, check the backend terminal and run `bash scripts/signed-sitl.sh status` in Ubuntu. HTTPS listens on loopback TCP 8443.
- For a CA mismatch, compare the issuer and SHA-256 fingerprint with the operational Ubuntu browser CA. A synthetic or experimental runtime has its own CA.
- For an expiry or clock error, check the UTC time in Windows and Ubuntu and the validity dates above. Restore normal clock synchronization before changing certificates.
- Windows curl uses Schannel. CRYPT_E_NO_REVOCATION_CHECK means the verifier lacks usable revocation data. Verify the signed CRL's issuer and NextUpdate, then install the valid list under the current account. Managed Edge policies can require online CA revocation endpoints. Use the administrator-approved PKI if such a policy applies. [Microsoft Crypt32 revocation behavior](https://learn.microsoft.com/en-us/windows/win32/seccrypto/certificate-revocation-list-semantics) · [Microsoft Edge local anchors policy](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-browser-policies/requireonlinerevocationchecksforlocalanchors)

## Renew the browser leaf

Check dates before the demonstration. The standard browser leaf is issued for 30 days. With the stack stopped, renew it using the existing CA and server key. The CA must remain valid for at least 30 more days for this command. The new certificate keeps both SANs and the same Windows trust and revocation configuration.

```bash
set -e
state="${SENTINEL_RUNTIME_DIR:-$HOME/.local/state/sentinel-uav/handover-signed}"
pki="$state/browser-pki"
umask 077
openssl x509 -in "$pki/ca.pem" -checkend 2592000 -noout
work=$(mktemp -d "$pki/.renew.XXXXXXXX")
cat > "$work/leaf.ext" <<'EXT'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EXT
openssl req -new -key "$pki/browser.key" -subj '/CN=Sentinel browser' -out "$work/leaf.csr"
openssl x509 -req -in "$work/leaf.csr" -CA "$pki/ca.pem" -CAkey "$pki/ca.key" \
  -set_serial "0x$(openssl rand -hex 16)" -days 30 -sha256 \
  -extfile "$work/leaf.ext" -out "$work/browser.pem"
openssl verify -CAfile "$pki/ca.pem" -purpose sslserver -verify_hostname localhost "$work/browser.pem"
openssl verify -CAfile "$pki/ca.pem" -purpose sslserver -verify_ip 127.0.0.1 "$work/browser.pem"
cp -p -- "$pki/browser.pem" "$work/browser-previous.pem"
mv -- "$work/browser.pem" "$pki/browser.pem"
```

Restart the backend and repeat the strict Windows HTTPS check. Keep the previous leaf in the private backup directory. When the browser CA itself expires, stop the lab, archive browser-pki as a private backup, and run the standard init-https command against the same runtime to create a new browser-only CA. Create and verify its CRL, then repeat the one-time Windows import for the new CA. The intake CA, MAVLink keys, accounts and database use separate paths.
