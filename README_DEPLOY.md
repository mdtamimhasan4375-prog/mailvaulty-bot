# MailVaulty Bot — Deploy to Render.com (via GitHub)

## Accounts (already made — do NOT create new ones)
- **GitHub account email:** mdtamimhasan4375@gmail.com
- **GitHub username:** mdtamimhasan4375-prog (created 2026-12-11, signed in)
- **Render account:** already created + signed in (2026-12-11, via GitHub authorize
  mdtamimhasan4375-prog). Dashboard shows "My Workspace".
- What is still left: create the GitHub repo → push this code → create the
  Render Background Worker → set the env vars in the Render dashboard → deploy.

## Important — which Render service?
- Use a **Background Worker** (paid, from **$7/month**). A Telegram bot must run
  24/7. A **free web service SLEEPS after 15 minutes idle** — it CANNOT run
  this bot. Do not pick "Web Service".
- Region: pick any region where Telegram works (Render's default regions are
  fine). Binance is NO LONGER used — the old 451 geo-block does not matter.

## Step 1 — Create the GitHub repo
1. GitHub-এ যান (mdtamimhasan4375-prog দিয়ে signed in আছেন), **New repository**।
2. Repo name: `mailvaulty-bot` (যেকোনো নাম চলবে, এটাই সহজ)।
3. **Public** বা **Private** — যেকোনোটা (Private ভালো, কারণ code-এ কোনো secret
   নেই তবুও)।
4. "Add a README" / ".gitignore" / "license" — কিছুই টিক দেবেন না (local-এ
   সব তৈরি আছে)।
5. **Create repository**।

## Step 2 — Push this code
Local repo তৈরি আছে (`git init` + initial commit করা)। Terminal-এ এই folder থেকে:
```bash
cd ~/workspace/mailvaulty-bot
git remote add origin https://github.com/mdtamimhasan4375-prog/mailvaulty-bot.git
git branch -M main
git push -u origin main
```
GitHub username/password চাইলে GitHub-এর Personal Access Token ব্যবহার করুন
(Settings → Developer settings → Personal access tokens) — password দিয়ে
push হয় না।

**যা push হবে:** `bot.py`, `render.yaml`, `Procfile`, `.gitignore`,
`README.md`, `README_DEPLOY.md`, `.env.example`, `requirements.txt`,
`watchdog.sh`, `mailvaulty-bot.service`।
**যা push হবে না (`.gitignore` করা):** `.env` (bot token!), `.venv/`,
`bot.log`, `users.json`, `orders.json`, `balances.json`, `prices.json`,
`stock.json`, `gmails*.txt`, `used_gmails.txt`, `proofs/`।

## Step 3 — Create the Render Background Worker
1. Render dashboard → **New +** → **Background Worker**।
2. **Connect GitHub** (mdtamimhasan4375-prog authorize করা আছে) → repo
   `mailvaulty-bot` সিলেক্ট করুন।
3. Render `render.yaml` নিজে থেকে চিনবে: Name `mailvaulty-bot`, Runtime
   Python, Build Command `pip install -r requirements.txt`, Start Command
   `python bot.py`।
4. **Instance Type:** Starter ($7/month) বা তার উপরে — এটাই সবচেয়ে সস্তা
   যেটা 24/7 চলে।
5. **Environment Variables** — Render dashboard-এ (Environment tab) এই
   value-গুলো বসান (কোনো value code/repo-তে নেই, শুধু dashboard-এ):
   - `TELEGRAM_BOT_TOKEN` — BotFather-এর token (`.env`-এ আছে)
   - `ADMIN_TELEGRAM_ID` — `8745990444`
   - `BINANCE_UID` — `1131907349`
   - `GMAILS_FILE` — `gmails.txt`
   - `PAYMENT_PAGE_URL` — payment page-এর link (যদি থাকে)
   - `MINI_APP_URL` — Mini App-এর link (যদি থাকে)
6. **Create Background Worker** → Deploy শুরু হবে। Log-এ
   "MailVaulty Bot চালু হয়েছে" + "Manual admin approval: ON" দেখলে বুঝবেন
   bot চলছে।

## Step 4 — Data files (important!)
- `users.json`, `orders.json`, `balances.json`, `prices.json`, `stock.json`,
  `gmails*.txt`, `proofs/` — এগুলো git-এ যায় না, তাই Render-এ নতুন করে
  বসাতে হবে:
  - **Option A (recommended):** Render-এ **Persistent Disk** লাগান
    (Worker → Disks → Add Disk, mount path `/opt/render/project/src` বা
    code-এর data folder) — তাহলে redeploy/restart-এ balance/order মুছবে না।
  - **Option B:** Deploy-এর পর `/setstock` দিয়ে stock আবার বসান, আর
    Gmail file (.txt) admin হিসেবে bot-কে পাঠান। পুরনো balance/order
    হারিয়ে যাবে।
- **দুটি জায়গায় একসাথে bot চালাবেন না!** Render-এ চালু করার আগে এই
  কম্পিউটারের bot + watchdog cron বন্ধ করুন, নাহলে দুটি instance একসাথে
  Telegram-এ লড়াই করবে (409 Conflict) আর একই মেসেজ দুইবার যাবে।

## After deploy — check
- Render log-এ startup line + কোনো error নেই কি না দেখুন।
- Telegram-এ @MailVaultyBot-কে `/start` পাঠান — reply আসলে bot live।
- Admin (8745990444) হিসেবে `/stats` পাঠান — কাজ করলে admin gating ঠিক আছে।

## Stop / rollback
- Render dashboard → Worker → **Suspend** করলে bot বন্ধ হবে।
- কোনো সমস্যা হলে এই কম্পিউটারের backup চালু করা যায়:
  `~/workspace/mailvaulty-bot/bot.py.bak.20261211_164016` (Binance auto-payment
  সহ পুরনো version — শুধু emergency-তে)।
