# Jerry Dashboard — Simple Operations Guide

The dashboard runs in the cloud on **Railway** and is always on, even with
the Mac off. Live at: **https://dashboard.jerrytrade.com**

---

## The one thing to check: where's my data coming from?

Open this in any browser:

```
https://dashboard.jerrytrade.com/api/data_source
```

- `"last_source": "schwab"`  → ✅ real-time Schwab prices (good)
- `"last_source": "yfinance"` → ⚠️ fell back to delayed data — fix Schwab below

---

## Fix Schwab (when it falls back to yfinance)

This happens if the Schwab token expires. Three steps:

1. **On your Mac**, mint a fresh token:
   ```
   jerry auth
   ```
   (Log in, copy the redirected `127.0.0.1:8182` URL, paste it back.)
   Then show it so you can copy it:
   ```
   cat ~/.jerry-dashboard/schwab_token.json
   ```

2. **In Railway** → `web` service → **Console** tab, paste it in:
   ```
   cat > /data/schwab_token.json
   ```
   Press Enter, paste the token, press Enter, then **Ctrl + D**.

3. **Restart**: Railway → `web` → **Deployments** → top one → **⋮** → **Restart**.

Check `/api/data_source` again — should say `"schwab"`.

> Keep `jerry` **stopped** on the Mac (`jerry stop`). Only Railway should use
> Schwab, or the two fight over the token.

---

## Fix "Invalid SSL certificate" / Error 526 (the site is down)

**What you see:** a Cloudflare page saying **Invalid SSL certificate ·
Error 526**, with Browser ✅, Cloudflare ✅, and your host ❌.

**What it means:** the app is fine. Railway's security certificate for
`dashboard.jerrytrade.com` has expired, and Cloudflare is set to refuse a
server whose certificate it cannot verify. Nothing to do with the code, a
deploy, or anything you changed.

**The fix — about a minute:** Cloudflare → `jerrytrade.com` → **SSL/TLS →
Overview → Configure** → choose **Full**, *not* Full (strict) → save. Reload
after a minute. **Leave it on Full.**

- Railway's own instructions say so: with the orange cloud on, use Full;
  Full (strict) "will not work as intended"
  (docs.railway.com → Networking → Working with domains).
- The login stays on the whole time, and the traffic between Cloudflare and
  Railway is still encrypted. What Full gives up is Cloudflare checking that
  Railway's certificate is in date and names your domain.
- The site went down twice on Full (strict), 2026-09-15 and 2026-12-26. This
  page said to keep it there until December 2026. It was wrong.

**Why the certificate expires at all.** It lasts 90 days and Railway renews
it by itself, but the renewal has to fetch a page under
`/.well-known/acme-challenge/` on your domain, and Cloudflare's login
answers that instead (measured 2026-12-26: it is sent to the login page). On
Full an expired certificate no longer matters. If you want it renewed
anyway, "Switching the alarm on" below lets that path through in the same
step.

### If Full does not bring it back

Step Cloudflare out of the way so Railway can make a new certificate. **While
the cloud is grey there is no login**, so keep it to minutes; if
`ORIGIN_SECRET` is set the app refuses everyone in that window, which is
what you want.

1. **Cloudflare → DNS → `dashboard` → Edit.** Click the **orange cloud so it
   turns grey** ("DNS only"). Save.
2. **Railway → `web` → Settings → Networking.** Wait for the green check next
   to `dashboard.jerrytrade.com`: usually minutes, up to an hour.
3. **Cloudflare → DNS → `dashboard` → Edit → click the cloud back to
   ORANGE.** Save. Check it worked (below).

Only if step 2 never goes green: remove the domain there with the **trash
icon**, add it again with **+ Custom Domain**, and copy the **new** CNAME
value (and the `_railway-verify.dashboard` TXT value, if it changed) into
Cloudflare. Do that once, not repeatedly: Let's Encrypt allows five of the
same certificate a week, then refuses for seven days.

Step 3 is not optional: **Cloudflare Access only applies to traffic that
goes through Cloudflare, which is only while the cloud is orange.**

**Orange alone does not make the dashboard private: the Railway address is
a second door. See "Closing the Railway back door" below.**

**How to check it worked.** From any terminal:

```
curl -sS -o /dev/null -w "%{http_code}\n" https://dashboard.jerrytrade.com/
```

**What counts as good depends on which step you are on**, because the grey
cloud takes Cloudflare Access out of the path:

| Where you are | Good | Why |
|---|---|---|
| Cloud GREY (step 2) | **`200`**, or **`403`** once the origin check is on | Railway is answering you directly with a working certificate. There is no Access login in the way, so you get the app (`200`), or, with `ORIGIN_SECRET` set, the app's own refusal (`403`, `forbidden: origin check failed`): Cloudflare is not in the path to add the secret. Either one means the certificate works. |
| Cloud back ORANGE (step 3) | **`302`** | Cloudflare Access is bouncing a signed-out visitor to the login. |

Either way, `000` with *"certificate has expired"* means the renewal has not
gone through yet, and `526` means Cloudflare is still on Full (strict). A
`302` only proves the login works: it is sent before Cloudflare contacts
Railway. Open the dashboard itself to be sure.

**To read the certificate itself**, ask the Railway host for the custom
domain by name. That is exactly what Cloudflare does, so it sees the
certificate Cloudflare judges:

```
openssl s_client -connect THE-RAILWAY-ADDRESS:443 \
  -servername dashboard.jerrytrade.com < /dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates
```

`THE-RAILWAY-ADDRESS` is the `*.up.railway.app` value on Railway's
Networking page. `notAfter` is the expiry.

> **Not** `curl -v https://dashboard.jerrytrade.com`. While the cloud is
> orange that inspects **Cloudflare's** edge certificate, which is always
> healthy — it will happily print `SSL certificate verify ok.` at the exact
> moment Cloudflare is returning 526, because the certificate that expired
> is Railway's, on the hop Cloudflare makes behind the scenes. That command
> only tells you about Railway while the cloud is grey.

### Closing the Railway back door

**Why.** Putting the cloud back to orange protects `dashboard.jerrytrade.com`.
It did **not** make the dashboard private, because the Railway address
served it too, and Cloudflare Access never sees that traffic. Measured
before v5.49, going straight to Railway with no credentials whatsoever:

```
GET /            200   the dashboard loads, no login
GET /config.js   200   hands over the API key
GET /api/prefs   401   without the key
GET /api/prefs   200   with the key config.js just gave out
```

**What the app does now (v5.49).** When the Railway variable `ORIGIN_SECRET`
is set, the app answers only requests that carry that same value in a
header called `X-Origin-Secret`. You set up Cloudflare to add that header
to every request it passes on to Railway, which it only does after Access
has let the request in. A request that goes to the Railway address
directly has no header, so it gets `403 forbidden: origin check failed`:
no page, no `config.js`, no API. Until `ORIGIN_SECRET` is set, nothing
changes, so until then **treat the `*.up.railway.app` address as a
secret**: keep it out of issues, screenshots and commit messages.

**Do it in this order: Cloudflare first, Railway second.** The other way
round, the app starts refusing everything before Cloudflare sends the
header, and the dashboard is locked until you finish.

1. **Make a secret.** In a Terminal: `openssl rand -hex 32`. Copy the 64
   characters it prints into your password manager. Don't paste it
   anywhere else: not in GitHub, not in a chat, not in a screenshot.
2. **Cloudflare adds it.** dash.cloudflare.com → `jerrytrade.com` →
   **Rules → Overview → Create rule → Request Header Transform Rule**
   (on the older dashboard: **Rules → Transform Rules → Modify Request
   Header → Create rule**).
   - Rule name: `Origin secret to Railway`
   - *If incoming requests match…* → **Custom filter expression**:
     Field **Hostname**, Operator **equals**, Value
     `dashboard.jerrytrade.com`
   - *Then…* → **Set static** → Header name `X-Origin-Secret` → Value: the
     secret from step 1
   - **Deploy.** Nothing changes yet: the app ignores the header until
     step 3.
3. **Railway checks it.** Railway → `web` → **Variables → New Variable** →
   name `ORIGIN_SECRET`, value: the same secret → save. Railway redeploys
   (about a minute). The start of the new deploy's log says
   `Origin check: ON, X-Origin-Secret required`.
4. **Check it worked.**
   - Open https://dashboard.jerrytrade.com: it loads as before, after the
     Access login.
   - The Railway address now refuses. `THE-RAILWAY-ADDRESS` is the
     `*.up.railway.app` value on Railway's Networking page:
     ```
     curl -s -o /dev/null -w "%{http_code}\n" https://THE-RAILWAY-ADDRESS/
     curl -s https://THE-RAILWAY-ADDRESS/config.js
     ```
     The first prints `403`, the second `forbidden: origin check failed`.
   - The site alarm (below) stays green: it goes through Cloudflare, so its
     requests get the header too.
5. **Then rotate the API key.** It was committed to `config.js` in this
   repo until v5.49, so it is public. Now it's one change on Railway:
   SECURITY_NOTES.md, "Rotating `API_KEY`".

**If the dashboard itself says `forbidden: origin check failed`,** the
Cloudflare rule and the Railway variable don't match (a character missing,
a space pasted in, or the rule's hostname not matching). The quickest way
back is to delete `ORIGIN_SECRET` on Railway, which puts things back as they
were, then fix the rule and add the variable again. The site alarm reports
this as `ORIGIN SECRET`.

**Changing the secret later, without a gap:** set `ORIGIN_SECRET` on Railway
to `NEW,OLD` (both values, comma between), change the Cloudflare rule's
value to `NEW`, then set `ORIGIN_SECRET` to `NEW` alone.

**Two things that must not use the Railway address once this is on:**

- **A Railway health check.** None is set up today. If you ever add one
  (Railway → `web` → Settings → Deploy → Healthcheck Path), use `/healthz`:
  it is the one path that answers without the secret, and all it says is
  `ok`. Any other path gets 403, and Railway would fail every deploy.
- **Schwab's one-click sign-in.** If `SCHWAB_REDIRECT_URI` is set, it must
  point at `https://dashboard.jerrytrade.com/...`, not at the Railway
  address, or Schwab's redirect back is refused.

**Why a shared header and not Access's own token.** Cloudflare also adds a
signed Access token (`Cf-Access-Jwt-Assertion`) to the requests it lets
through. Checking it properly means verifying an RSA signature against keys
the app would download from Cloudflare: a new dependency (or hand-written
crypto) and a network call on the request path. The header does the same
job here with neither: only Cloudflare knows the value, and Cloudflare only
forwards a request to Railway after Access has passed it. Not done; it
could be added later as a second check.

**One trap worth knowing.** Railway keeps old addresses alive for a while,
and an old one will still answer a plain request while having no valid
certificate. So "the old address responds" proves nothing, and neither does
"the old address says 403". The only
address that counts is the one Railway's Networking page shows **right
now**.

---

## The site alarm (so you find out before you notice)

Two things watch whether the dashboard can be reached (v5.51):

1. **The app itself, every ten minutes.** It asks for its own public address,
   out through Cloudflare and back, and pushes to your phone (the same ntfy
   or Pushover as your other alerts) when that fails twice in a row, once an
   hour while it lasts, and once more when it is back. In both outages so far
   the app was running and only the road to it was broken, which is exactly
   what this sees. It also pushes if a stranger ever gets in without the
   login.
2. **GitHub, a few times a day.** For the day the app itself is what died. It
   is scheduled every ten minutes, but GitHub really runs it every three to
   seven hours. A problem shows as a failed run, and GitHub emails you.

**Before v5.51 there was no alarm.** The GitHub check needed secrets that were
never added; every run said `NOT CONFIGURED` and showed green.

### Switching the alarm on

The login has to let one address through: `/healthz`, which answers `ok` and
nothing else. Until then the alarm is half on: it can tell if the login
disappears, but not if the site goes down. The push card (Manage tab) says
which.

1. **one.dash.cloudflare.com → Access → Applications → Add an application →
   Self-hosted.** Name it `Dashboard health check`.
2. Add two addresses (public hostnames), both with subdomain `dashboard` and
   domain `jerrytrade.com`:
   - path `healthz`
   - path `.well-known/acme-challenge/*` (this one lets Railway renew its
     certificate)
3. Add a policy: name `Anyone`, **Action: Bypass**, Include: **Everyone**.
   Save.
4. Check it: open https://dashboard.jerrytrade.com/healthz in a private
   window. It says `ok`. Then open https://dashboard.jerrytrade.com there: it
   must still ask you to log in.

Nothing else is needed. These GitHub secrets (**Settings → Secrets and
variables → Actions**) are optional extras:

| Secret | What it adds |
|---|---|
| `NTFY_TOPIC`, or `PUSHOVER_APP_TOKEN` + `PUSHOVER_USER_KEY` | a push from the GitHub check too, not only the email |
| `CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`, `JT_API_KEY` | it reads the app's own data through a Cloudflare service token instead of `/healthz` |
| `RAILWAY_ORIGIN_HOST` | the certificate's expiry, fourteen days ahead (only matters on Full (strict)) |

**What the alerts mean.**

| It says | What happened | What to do |
|---|---|---|
| `ORIGIN CERTIFICATE` | the 526 — certificate expired | Cloudflare → SSL/TLS → **Full** (above) |
| `ORIGIN DOWN` | Cloudflare cannot reach Railway | Railway: deployed? in credit? |
| `WIDE OPEN` | **a stranger reached the dashboard** | set the DNS record back to Proxied (orange) now |
| `BLOCKED BY ACCESS` | the service token was refused | remake it in Cloudflare → Access → Service Auth and update the secrets |
| `CERTIFICATE EXPIRING` | 14 days or fewer left; said once a day, and the run stays green | do the certificate fix on a quiet evening |
| `NOT SET UP` | the login answered `/healthz` | "Switching the alarm on" above |
| `UNREACHABLE` | no answer at all | check Railway and Cloudflare are both up |

**To check it by hand:**

```
JT_BASE=https://dashboard.jerrytrade.com python3 monitor_uptime.py
```

No `FAIL` or `NOT WATCHING` line, and exit `0`, is healthy.

---

## How updates work

Edit code → push to GitHub `main` → Railway redeploys automatically. Nothing
else to do.

---

## Where things live on Railway (`web` service)

- **Variables tab** — settings & secrets:
  - `JERRY_DATA_DIR = /data` (where the watchlist + token are saved)
  - `SCHWAB_APP_KEY`, `SCHWAB_APP_SECRET` (your Schwab app credentials)
  - `API_KEY` (the page gets it through `config.js`; nothing to commit)
  - `ORIGIN_SECRET` (shuts the Railway address; see "Closing the Railway
    back door")
- **Volume** (`web-volume`, mounted at `/data`) — keeps the watchlist and
  Schwab token forever, across restarts.
- **Custom domain** — `dashboard.jerrytrade.com` (DNS lives in Cloudflare as a
  `CNAME` pointing at whatever address Railway's Networking page currently
  shows, set to **Proxied / orange cloud**). Orange is required: Cloudflare
  Access — the login that keeps the dashboard private — only applies while
  the traffic goes through Cloudflare. The only time it should be grey is
  the few minutes of the certificate fix above.

---

## The volume is not optional any more

The Investment tab records something every trading day that **cannot be got
back**: the end-of-day option chain for each followed ticker, the valuation
state behind each recommendation, and the long-dated contracts around the
money. There is no source anywhere this app can reach that sells an option
chain as it stood on a past date. A trading day that goes uncaptured stays
uncaptured, and a day that gets erased is gone the same way.

All of it is written under `JERRY_DATA_DIR`. **If the volume is not
attached, every day of it is erased on the next deploy.**

**How to check, in ten seconds:** open the Investment tab → **PRODUCTION
READINESS** → read the first line.

- **READY TO ACCUMULATE DATA** — *"Data directory sits on a different
  filesystem from the container root. Persistent volume confirmed."* The
  volume is attached and working. Nothing to do.
- **BLOCKED — PERSISTENT STORAGE NOT CONFIRMED**, with either
  *"Data directory is on the container's own filesystem. Prospective history
  will be lost on redeploy."* or *"Persistent volume could not be confirmed.
  Treating production collection as NOT READY."* — **this is the one to act
  on.** Attach the volume in Railway and set `JERRY_DATA_DIR` to its mount
  point, then redeploy. Everything captured before that is already lost, and
  everything captured after is safe.

An unconfirmed volume is treated the same as no volume. A detached Railway
volume leaves an ordinary `/data` directory on the container's own disk
behind, which looks right and is not, so the panel will not call it safe
until it can see the mount.

The same panel lists the exact directory each thing is written to — the
investment history, the option chains, the long-dated contracts, the
capture-health log and the configuration archive — so there is never a
question of where to look.

The same panel says how much a year of it will cost in disk: about
**600 megabytes a year** at forty followed tickers, and about **1.2
gigabytes** once the chain store reaches its 500-day limit. Size the volume
above that.

---

## Watch the cost

Railway shows your remaining credit in the top bar. If it runs low and you
want the app to stay up, add a payment method / upgrade the plan so it
doesn't pause.

---

## Quick reference

| I want to… | Do this |
|------------|---------|
| Open the app | https://dashboard.jerrytrade.com |
| Check data source | open `…/api/data_source` |
| Check the Investment data will survive a deploy | Investment tab → **PRODUCTION READINESS** |
| Check yesterday's capture actually ran | Investment tab → **Data readiness** |
| Fix Schwab | `jerry auth` → paste token in Railway Console → Restart |
| Site shows **Error 526** | Cloudflare → SSL/TLS → **Full**, not Full (strict), and leave it there |
| Site says **forbidden: origin check failed** | the Cloudflare rule and Railway's `ORIGIN_SECRET` don't match; delete the variable to get back in, then fix |
| Rotate the API key | Railway → Variables → `API_KEY` → new value (SECURITY_NOTES.md) |
| Check the site alarm is on | Manage tab → **Push notifications** card |
| Update the app | push to GitHub `main` |
| Run it locally again | `python options_dashboard.py --serve --port 8765` |
