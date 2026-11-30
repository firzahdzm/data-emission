# Deploy to a Linux VPS

Target: Ubuntu 22.04+ / Debian 12+ (anything with systemd + python3.11+).

## 1. Provision the server

Minimum spec (more than enough):
- 1 vCPU
- 1 GB RAM (2 GB nyaman)
- 10 GB SSD
- Outbound HTTPS to `api.taostats.io` and `api.sn56.io`

## 2. System prerequisites

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git nginx apache2-utils

# (Optional) Python 3.12+ if your distro ships an older default:
# sudo apt install software-properties-common
# sudo add-apt-repository ppa:deadsnakes/ppa
# sudo apt install python3.12 python3.12-venv
```

## 3. Create service user + directory

```bash
sudo useradd -r -s /usr/sbin/nologin -d /opt/emission-tracker emission
sudo mkdir -p /opt/emission-tracker /opt/emission-tracker/data /opt/emission-tracker/logs
sudo chown -R emission:emission /opt/emission-tracker
```

## 4. Clone + install

```bash
sudo -u emission -H bash <<'EOF'
cd /opt/emission-tracker
git clone https://github.com/firzahdzm/data-emission.git .
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .
EOF
```

## 5. Configure `.env`

```bash
sudo -u emission tee /opt/emission-tracker/.env > /dev/null <<EOF
TAOSTATS_API_KEY=tao-YOUR-REAL-KEY-HERE
LOG_LEVEL=INFO
EOF
sudo chmod 600 /opt/emission-tracker/.env
sudo chown emission:emission /opt/emission-tracker/.env
```

Create the runtime config from the example template:

```bash
sudo -u emission cp /opt/emission-tracker/config.example.yaml /opt/emission-tracker/config.yaml
sudo -u emission nano /opt/emission-tracker/config.yaml   # add the real team roster
sudo chmod 640 /opt/emission-tracker/config.yaml
```

Each entry under a person's `hotkeys` is one wallet. The mapping form
carries the owning coldkey and a label; the bare-string form still works
for a hotkey whose coldkey is unknown:

```yaml
team:
  - name: Firza
    hotkeys:
      - hotkey: 5DXVNvDm...
        coldkey: 5Fnhiibt...
        label: I
      - hotkey: 5GpcTKW7...
        coldkey: 5HERhLCK...
        label: (old)
```

All of a person's wallets accumulate into the same per-period total, so a
pre-rotation hotkey that is still earning keeps counting alongside the new
ones. Coldkeys drive the wallet-balance cards on the dashboard.

`config.yaml` is gitignored; team rosters never enter the public repo. Transfer your real roster from a trusted source (your laptop, password manager) — not from a public channel.

## 6. Install systemd unit

```bash
sudo cp /opt/emission-tracker/deploy/emission-tracker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now emission-tracker
sudo systemctl status emission-tracker
```

Watch logs:

```bash
sudo journalctl -u emission-tracker -f
```

Sanity check (local on the VPS):

```bash
curl http://127.0.0.1:8000/api/healthz   # → "ok"
```

First real snapshot completes in ~5.5 minutes (22 hotkeys × 15s rate-limit gap). Check progress:

```bash
sudo journalctl -u emission-tracker --since "10 min ago" | grep snapshot
```

## 7. Expose via nginx + Basic Auth + HTTPS

The app has no built-in auth — **do not bind it to 0.0.0.0 directly**.

```bash
# Basic auth file
sudo htpasswd -c /etc/nginx/.htpasswd_emission YOUR_USERNAME
# (you'll be prompted for a password)

# nginx config
sudo cp /opt/emission-tracker/deploy/nginx.conf.example /etc/nginx/sites-available/emission-tracker
# Edit server_name + cert paths to match your domain:
sudo nano /etc/nginx/sites-available/emission-tracker
sudo ln -s /etc/nginx/sites-available/emission-tracker /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

# Let's Encrypt (replaces the listen 80 block with HTTPS redirect)
sudo apt install certbot python3-certbot-nginx
sudo certbot --nginx -d emission.example.com
```

Open https://emission.example.com in a browser and log in.

## 7bis. The app's own login (replaces Basic Auth)

Basic Auth has no logout — the browser holds the credentials until every
window is closed — and its prompt is the browser's, not the app's. The
tracker now serves its own login page and issues a signed session cookie,
so `auth_basic` in nginx can go.

**Order matters.** Configure the users first, verify you can log in, and
only then remove `auth_basic`. Doing it the other way round leaves the
site open to the internet in between.

### 1. Hash a password for each person

```bash
sudo -u emission /opt/emission-tracker/.venv/bin/python \
    -m emission_tracker.web.passwords
# asks twice, prints: scrypt$16384$8$1$…$…
```

### 2. Put them in `config.yaml`

```yaml
auth:
  session_secret: "<32+ random characters — see below>"
  session_hours: 168          # a week; the cookie expires on its own
  users:
    admin:  "scrypt$16384$8$1$…"
    susnet: "scrypt$16384$8$1$…"
```

Generate the secret with `openssl rand -hex 32`. Changing it later logs
everyone out, which is the emergency lever if a laptop goes missing.

Only hashes live in the file — never a plaintext password. Keep it
`chmod 600` and owned by the service user anyway; it also holds the
TaoStats key.

`admin_users` is unchanged and still names who may settle periods and
spend from the wallets. A user in `auth.users` but not in `admin_users`
can see the dashboard and nothing else.

**An empty `auth.users` disables the gate** — that is what keeps an
upgrade from locking out a deployment still fronted by Basic Auth. So
never "disable login" by emptying it while nginx no longer asks either.

### 3. Restart and check

```bash
sudo systemctl restart emission-tracker
```

Open the site in a private window: you should get the tracker's own login
page, and your name plus a **Keluar** button in the header afterwards.

### 4. Only now, remove Basic Auth from nginx

```bash
sudo nano /etc/nginx/sites-enabled/emission     # delete the two auth_basic lines
sudo nginx -t && sudo systemctl reload nginx
```

Leave `proxy_set_header X-Remote-User $remote_user;` in place or remove
it — with `auth_basic` gone it forwards an empty value either way, and
the session cookie is what the app reads first.

### Tingkatan akses

Tiga tingkat, ditentukan oleh dua daftar di `config.yaml`:

| Tingkat | Di config | Boleh |
|---|---|---|
| Penonton | ada di `auth.users` saja | lihat semua halaman |
| Pembayar fee | `fee_users` | + tombol Pay fee, riwayat aksi |
| Admin | `admin_users` | + unstake, treasury, refresh saldo, tutup periode |

```yaml
admin_users:
  - admin
fee_users:
  - susnet
```

Admin sudah otomatis boleh membayar fee, jadi tidak perlu ditulis dua
kali.

Pemisahannya bukan soal kepercayaan melainkan soal bentuk risikonya:
pada pembayaran fee, signer yang menentukan tujuan **dan** harganya, jadi
paling jauh yang bisa terjadi adalah membayar fee yang tidak perlu. Unstake
dan transfer treasury menentukan jumlahnya saat eksekusi dan menjual ke
pasar — itu tetap di tangan admin.

Tombol yang tidak boleh dipakai tidak ditampilkan sama sekali, bukan
ditampilkan lalu menjawab 403.

### Removing someone's access

Delete their line from `auth.users` and restart. Their existing session
stops working immediately: every request re-checks the name against the
config, so revocation does not wait for the cookie to expire.

## 7a. Grant admin powers (settle/unsettle periods)

The web UI has a `[Close period]` button and a `[Delete settlement]` button that only appear for usernames listed in `config.yaml` under `admin_users`. nginx forwards the Basic Auth username to the app via the `X-Remote-User` header (this is wired up in the example nginx config).

To make a Basic-Auth user an admin, edit `config.yaml`:

```yaml
admin_users:
  - admin     # must exactly match the htpasswd username used at /etc/nginx/.htpasswd_emission
```

```bash
sudo systemctl restart emission-tracker
```

Non-admin users see no Close/Delete buttons; even hitting `POST /api/settlements` directly returns 403.

### Locking the admin header to nginx

`X-Remote-User` is only meaningful if nginx is the only party that can set
it. Generate a secret, put the same value in both places, and the app will
ignore the header on any request that arrives without it:

```bash
openssl rand -hex 32
# → paste into proxy_set_header X-Auth-Proxy in the nginx site
# → and into proxy_secret in /opt/emission-tracker/config.yaml
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl restart emission-tracker
```

Verify from the VPS that bypassing nginx no longer works:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X DELETE \
     -H "X-Remote-User: admin" http://127.0.0.1:8000/api/settlements/999999
# 401 = closed. 404 = the header still works directly; the secret is not matching.
```

`EMISSION_DEV_USER` must never appear in `/opt/emission-tracker/.env`. It is
a local-development hatch that makes every request an admin. The app now
ignores it whenever `proxy_secret` is set (and logs a warning when it does),
but on a box where the secret is still empty it is a complete bypass of the
admin gate — and the admin gate is what stands between a stray HTTP request
and the wallets.

## 7b. The signer service

The two money buttons (pay tournament fees, unstake all) are not signed by
the dashboard. A separate unit, `emission-signer`, runs as its own user and
accepts exactly two operations over a unix socket, with the destination
address and fee table hard-coded. A compromised dashboard can therefore pay
the tournament address and nothing else. Everything below is what makes that
split actually work on the host.

**No wallet unlock values are stored anywhere.** The admin types the wallet's
unlock value into the dashboard at the moment they click, and it travels with
that one request. Neither operation is ever scheduled or retried, so
unattended signing was never a requirement — and skipping it means a host
compromise yields the encrypted keyfiles with nothing to open them.

The honest cost: the value now passes through the web tier, which is the
least-trusted component here. It is bounded because the dashboard holds no
keyfiles, so a captured value on its own cannot move anything. Serve the
dashboard over HTTPS — §7 already requires it — and never over plain HTTP.

Run these in order.

### 1. Create the signer user

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin signer
# The socket is 0660 signer:emission — the tracker reaches it through the
# group, so the signer must be in it.
sudo usermod -aG emission signer
```

### 2. Make the wallets readable by the signer

`ReadOnlyPaths=/root/.bittensor/wallets` in the unit only *restricts* — it
grants nothing. Two separate things block the `signer` user, and both have
to be dealt with:

- `/root` is mode 0700, so it cannot traverse into root's home at all.
- the coldkey files themselves are `0600 root:root`, so traversal alone
  would still not let it read them.

And there is a third, easy to miss: **`btcli` is a script whose shebang
points at `/root/.venv/bin/python3`**, so the interpreter lives inside
`/root` too. Moving the wallets elsewhere therefore does *not* free the
signer from `/root` — it would still need access there just to run btcli.
Escaping `/root` entirely means reinstalling bittensor-cli into a venv
outside it (~200 MB) for a small gain.

So: use an ACL, and grant the minimum.

```bash
sudo apt install acl   # if getfacl/setfacl are missing
sudo setfacl -m u:signer:x /root                          # traverse only
sudo setfacl -R -m u:signer:rX /root/.bittensor/wallets   # read the keyfiles
```

`x` without `r` on `/root` lets the signer pass *through* to paths it
already knows; it cannot list the directory. `/root/.venv` is already 0755,
so traversal is all btcli needs. Verify all three properties:

```bash
sudo -u signer test -r /root/.bittensor/wallets/<a wallet>/coldkey \
  && echo "can read a coldkey"
sudo -u signer ls /root >/dev/null 2>&1 \
  && echo "CAN list /root — too much" || echo "cannot list /root — correct"
sudo -u signer /usr/local/bin/btcli --version
```

Be clear-eyed about the cost: granting a service user traversal on `/root`
is a real widening of access. Any path under `/root` whose own mode permits
reading becomes reachable by `signer` from that moment on. What bounds the
damage is that this user runs one program that knows two operations and one
hard-coded destination.

### 3. Install the signer config

```bash
sudo mkdir -p /etc/emission-signer
sudo cp /opt/emission-tracker/deploy/signer.example.yaml \
        /etc/emission-signer/config.yaml
sudo chown root:root /etc/emission-signer/config.yaml
sudo chmod 0644 /etc/emission-signer/config.yaml
# Check wallet_path matches the choice made in step 2, and that
# max_transfer_tao / daily_cap_tao are the ceilings you want. They are
# enforced here, where a compromised dashboard cannot reach them.
sudo nano /etc/emission-signer/config.yaml
```

### 4. Nothing to install for wallet unlock values

There is no step here, and that is the point — no files to create, no
permissions to get right, nothing for a backup of `/etc` to leak. The
dashboard asks for the value when you click, and the signer uses it for one
btcli call.

Two things this does require of you:

- Each wallet's unlock value is its own. The signer picks the right
  environment variable from the wallet path, so you only have to type the
  value for the wallet whose card you clicked.
- If a wallet has no unlock value at all, btcli will not prompt and the
  action fails cleanly. Set one on that wallet before using the buttons.

Confirm the wallet names the signer will resolve, so a card maps to the
wallet you expect:

```bash
sudo -u signer btcli wallet list --wallet-path /root/.bittensor/wallets \
     --no-prompt --json-output | python3 -c \
  'import json,sys; [print(w["name"], w["ss58_address"]) for w in json.load(sys.stdin)["wallets"]]'
```

### 6. Install and start the unit

```bash
sudo cp /opt/emission-tracker/deploy/emission-signer.service \
        /etc/systemd/system/emission-signer.service
sudo systemctl daemon-reload
sudo systemctl enable --now emission-signer
sudo systemctl status emission-signer --no-pager
```

`RuntimeDirectory=emission-signer` makes systemd create and own
`/run/emission-signer` (0750 `signer:emission`) for the lifetime of the
unit, and remove it on stop. The socket lives inside it.

### 7. Verify the unlock environment variable

**Do this before trusting either button.** It is a local check: you type the
wallet's unlock value once, here, to prove the plumbing works. Nothing is
stored and nothing touches the chain.

The value is not passed under a fixed name — the correct env var name is
*derived from
the coldkey keyfile path* (`<wallet_path>/<wallet_name>/coldkey`,
uppercased, with every `/` and `.` turned into `_`, prefixed `BT_PW_`), by
`coldkey_password_env_var()` in `src/emission_tracker/signer/btcli.py`.
This mirrors `bittensor_wallet`'s own derivation
(`Wallet(...).coldkey_file.env_var_name()`), which is why relocating the
wallets (Option A above) changes the variable name too — but it is still
worth re-checking the two agree, since a future bittensor release could
change its derivation rule. First, ask the installed bittensor for the
authoritative name and compare it to what our function computes for the
same `wallet_path`/name:

```bash
sudo -u signer /root/.venv/bin/python3 -c "
from bittensor_wallet import Wallet
print(Wallet(name='goy', path='<your wallet_path>').coldkey_file.env_var_name())
"
sudo -u signer /opt/emission-tracker/.venv/bin/python3 -c "
from emission_tracker.signer.server import coldkey_password_env_var
print(coldkey_password_env_var('<your wallet_path>', 'goy'))
"
```

**The two commands must print the same string.** If they differ, the
installed bittensor changed its derivation and `coldkey_password_env_var`
in `src/emission_tracker/signer/btcli.py` must be updated to match before
any button will work.

Then unlock one coldkey locally, exporting the *computed* variable name
(not `BT_WALLET_PASSWORD`) — no chain interaction, no funds move:

```bash
sudo -u signer env "$(sudo -u signer /opt/emission-tracker/.venv/bin/python3 -c "
from emission_tracker.signer.server import coldkey_password_env_var
print(coldkey_password_env_var('/root/.bittensor/wallets', 'goy'))
")"='<that wallet's passphrase>' \
  /opt/emission-tracker/.venv/bin/python -c "
from bittensor_wallet import Wallet
w = Wallet(name='goy', path='/root/.bittensor/wallets')
w.unlock_coldkey()
print('passphrase accepted')
"
```

If it prints `passphrase accepted`, the name is right. **If it prompts
you for a password instead, the variable name is wrong for this
bittensor version** — the mismatch should already have shown up in the
comparison step above; fix `coldkey_password_env_var` in
`src/emission_tracker/signer/btcli.py` before the buttons will work at
all.

### 8. Restart the tracker and check it can reach the socket

The tracker unit now lists `/run/emission-signer` in `ReadWritePaths=`
(under `ProtectSystem=strict` everything outside `/dev`, `/proc` and `/sys`
is read-only, and `connect()` on a unix socket needs write permission on
the inode) and orders itself `After=emission-signer.service`. Reinstall it
and restart:

```bash
sudo cp /opt/emission-tracker/deploy/emission-tracker.service \
        /etc/systemd/system/emission-tracker.service
sudo systemctl daemon-reload
sudo systemctl restart emission-tracker
```

Then verify:

```bash
# Directory and socket, with the expected owner, group and mode:
sudo ls -ld /run/emission-signer                       # drwxr-x--- signer emission
sudo ls -l  /run/emission-signer/emission-signer.sock  # srw-rw---- signer emission

# The tracker's own user must be able to connect:
sudo -u emission python3 -c "
import socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect('/run/emission-signer/emission-signer.sock')
print('tracker can reach the signer')
"
```

A `PermissionError` here means the `emission` user cannot traverse
`/run/emission-signer` or write the socket inode — check the group on both,
and that the tracker unit really was reinstalled. `FileNotFoundError` means
the signer is not running; read `journalctl -u emission-signer`.

Refused attempts (unknown coldkey, per-request cap, daily cap) are logged by
the signer, not the dashboard. That log is the record that survives the web
app being compromised:

```bash
sudo journalctl -u emission-signer -n 50 --no-pager
```

## 7b-bis. Wallet induk: satukan dana dan distribusi

Dua tombol di panel wallet, keduanya memindahkan TAO antar coldkey tim.
Keduanya mati sampai dua hal dikonfigurasi:

1. **Di signer** (`/etc/emission-signer/config.yaml`):

```yaml
parent_coldkey: "5HERhLCKSpmTiRD6EpnsY7DUnVqUThaANhYgXYAWqZZ28fLB"
sweep_leave_tao: 0.015
```

`hotkeys:` (roster coldkey → hotkey) harus sudah terisi — daftar kunci di
peta itulah satu-satunya alamat yang boleh menerima transfer. Tidak ada
plafon jumlah; penguncian tujuan inilah penggantinya, jadi roster yang
kedaluwarsa bukan sekadar merepotkan, ia melonggarkan satu-satunya batas
yang ada.

2. **Di tracker** (`/opt/emission-tracker/config.yaml`):

```yaml
treasury_coldkey: "5HERhLCKSpmTiRD6EpnsY7DUnVqUThaANhYgXYAWqZZ28fLB"
```

Salinan di tracker hanya untuk memberi label baris audit dan
menyembunyikan tombolnya kalau belum diisi. Kalau keduanya berbeda,
jawaban signer yang berlaku.

Restart keduanya:

```bash
sudo systemctl restart emission-signer emission-tracker
```

### Yang harus diperiksa setelah dinyalakan

- **Satukan dana** membaca saldo tiap wallet dari chain lebih dulu (lewat
  btcli, bukan TaoStats), lalu mengirim `saldo − 0,015 τ` ke wallet induk.
  Wallet yang saldonya tidak terbaca dilewati dan disebut namanya di
  dialog — jangan abaikan daftar itu, wallet yang tidak terbaca bukan
  wallet yang kosong.
- **Distribusi** hanya bisa mengirim dari wallet induk ke coldkey yang ada
  di roster signer. Jumlahnya diketik admin per wallet; kolom kosong
  berarti wallet itu dilewati.
- Keduanya menjalankan satu transfer per wallet secara berurutan, jadi
  kegagalan satu wallet tidak menghentikan sisanya, dan ringkasan di akhir
  memisahkan berhasil / gagal / tidak pasti.

## 7c. Why a transfer was refused

`btcli` reports a refused transfer as `{"success": false}` and **gives no
reason at all in JSON mode** — a wrong unlock value and an insufficient
balance produce byte-identical output. Verified on this host. The dashboard
cannot tell you which it was, because btcli did not say.

Drop `--json-output` and it prints the reason. Run the same transfer by
hand, with the wallet's real unlock value:

```bash
sudo -u signer env HOME=/tmp \
  BT_PW__ROOT__BITTENSOR_WALLETS_<WALLET>_COLDKEY='<unlock value>' \
  /usr/local/bin/btcli wallet transfer \
      --destination 5Ef5JgNv14LY4UEQFHbRQkf8TnegDV3AfAbcsJe5T2w6VQdo \
      --amount 0.4 --wallet-name <wallet> \
      --wallet-path /root/.bittensor/wallets --no-prompt --verbose
```

Get the variable name right for the wallet — it is derived from the keyfile
path, so it differs per wallet:

```bash
sudo -u signer /opt/emission-tracker/.venv/bin/python3 -c "
from emission_tracker.signer.btcli import coldkey_password_env_var
print(coldkey_password_env_var('/root/.bittensor/wallets', '<wallet>'))"
```

**This command really does transfer** if everything checks out.

Do **not** try to make it safe by asking for an amount the wallet cannot
cover. btcli checks the balance *before* it unlocks the coldkey, so an
impossible amount reports "not enough balance" whatever the unlock value
is — proven by running it with a literal placeholder as the passphrase. It
tells you nothing about the passphrase.

To test the unlock on its own, with no chain call and no funds at risk,
ask the wallet library to open the coldkey directly:

```bash
sudo -u signer env HOME=/tmp \
  BT_PW__ROOT__BITTENSOR_WALLETS_<WALLET>_COLDKEY='<unlock value>' \
  /root/.venv/bin/python3 -c "
from bittensor_wallet import Wallet
Wallet(name='<wallet>', path='/root/.bittensor/wallets').unlock_coldkey()
print('unlock OK')"
```

`unlock OK` means the value and the variable name are both right, and a
refused transfer is about something else. A prompt or an error means the
unlock is the problem — that is what to fix first.

What the messages mean:

| btcli says | Cause |
|---|---|
| `Not enough balance … for fee … existential deposit` | Funds. Remember the fee (~0.0002 τ) and that the wallet must stay above the existential deposit. |
| A password prompt appears, or it aborts immediately | The unlock value is wrong, or the variable name does not match — run the unlock test above. |
| `❌ Not enough balance` with a balance you believe is wrong | The dashboard's figure may be stale; `btcli wallet balance` is the truth. |

## 8. Update workflow

When you change the code on your laptop and push:

```bash
# on VPS
cd /opt/emission-tracker
sudo -u emission git pull
sudo -u emission .venv/bin/pip install -e .     # only if pyproject deps changed
sudo systemctl restart emission-tracker
sudo journalctl -u emission-tracker -f
```

The startup cleanup will mark any snapshots stuck in `in_progress` (from the restart) as `failed`, so the `/history` view stays accurate.

Schema changes apply themselves: `init_schema` runs idempotent `ALTER TABLE`
statements at every startup, so no manual migration step exists.

**When the roster format changes, the code pull is not enough.** `config.yaml`
is gitignored, so `git pull` cannot deliver a new roster. Copy it from your
laptop first, then restart:

```bash
# on your laptop
scp config.yaml YOUR_USER@YOUR_VPS:/tmp/config.yaml

# on the VPS
sudo install -o emission -g emission -m 640 /tmp/config.yaml /opt/emission-tracker/config.yaml
rm /tmp/config.yaml
sudo systemctl restart emission-tracker
```

Skipping this leaves the tracker on the old roster: the new hotkeys are never
polled and the coldkey cards stay empty.

## 8a. Wallet and tournament balances

The dashboard's coldkey cards come from a second, slower job:

- **TaoStats** `/v1/accounts/{address}` — TAO balance per coldkey
- **Gradients** `api.sn56.io/tournament/balance/{coldkey}` (was api.gradients.io until 2026-11-24) — tournament
  deposit; no API key. Only a 404 saying "Coldkey balance not found" means that coldkey never paid a buy-in; any other 404 (a bare "Not Found" is a path the host no longer serves) is an error and leaves the card blank

It runs every `polling.balance_interval_hours` (default 24) and once at
startup when `run_on_startup` is true — without that startup run the cards
would sit empty until the next day, since an interval job's first firing is a
full interval away. One run is about four minutes for 15 coldkeys.

Admins can also trigger it from the dashboard button. Every TaoStats caller
shares one rate limiter, so the manual run, the daily job and the emission
snapshot cannot together exceed 5 requests/minute; a second click during a run
is refused with 409 rather than queued.

Check it after a deploy:

```bash
sudo journalctl -u emission-tracker | grep "balance refresh"
# → balance refresh — 15 coldkeys, wallet 15 ok / 0 fail, tournament 1 ok / 14 none / 0 fail
```

## 9. Backups

The whole state lives in one file: `/opt/emission-tracker/data/emissions.db`. A nightly cron is sufficient:

```bash
sudo crontab -e
# add:
0 3 * * * sqlite3 /opt/emission-tracker/data/emissions.db ".backup '/opt/emission-tracker/data/emissions-$(date +\%F).db'" && find /opt/emission-tracker/data -name 'emissions-*.db' -mtime +14 -delete
```

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Service won't start, `ImportError` | `pip install -e .` skipped | Re-run step 4 install |
| 401 on browser | Basic auth file missing/wrong | Re-run `htpasswd` (step 7) |
| All snapshots `failed` | Wrong `TAOSTATS_API_KEY` or no internet | Check `.env`, `curl api.taostats.io` from VPS |
| `Permission denied: data/emissions.db` | Wrong ownership | `chown -R emission:emission /opt/emission-tracker/data` |
| Dashboard shows nothing for 5+ minutes | First snapshot in progress | Wait ~10 min, check `journalctl` |
| Coldkey cards empty | `config.yaml` on the VPS has no coldkeys, or the balance job hasn't run | Copy the roster over (step 8), restart, watch for "balance refresh" in the log |
| All tournament balances blank | Egress to `api.sn56.io` blocked | `curl https://api.sn56.io/tournament/balance/<coldkey>` from the VPS |
| Snapshot slower than usual right after a restart | Snapshot and balance seeds share the rate limiter at startup | Expected; ~10 min instead of ~9 |
