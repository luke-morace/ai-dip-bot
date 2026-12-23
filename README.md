# AI dip bot (paper money only)

Once each weekday this bot checks seven tickers and buys the ones that have
fallen far enough below their 1-year high, within the limits in `config.yaml`.
It never sells. It can only reach Alpaca's paper (fake money) system.

## Set it up

**1. Get paper keys from Alpaca**
1. Sign up at alpaca.markets and switch to the **Paper** account.
2. Check that the paper balance is $100,000. The settings assume that amount.
3. Generate API keys from the paper dashboard. Copy both; the secret is shown once.

**2. Put the bot on GitHub**
1. On github.com, create a new repository named `ai-dip-bot` and set it to **Private**.
2. Choose "uploading an existing file". Drag in `bot.py`, `config.yaml`,
   `requirements.txt`, `test_bot.py` and `README.md`, then commit.
3. Choose Add file > Create new file. For the name, type exactly
   `.github/workflows/bot.yml`
4. Open `COPY-INTO-bot.yml.txt`, copy all of it into that new file, and commit.

**3. Add your keys**

In the repository, go to Settings > Secrets and variables > Actions > New
repository secret. Add two, with these exact names:
- `ALPACA_KEY_ID`
- `ALPACA_SECRET_KEY`

Never put the keys in a file or paste them into a chat.

**4. Do a practice run**

Open Actions > AI dip bot > Run workflow, and leave "Practice run" ticked. Do this
on a weekday between 8:50 AM and 2:50 PM Central, because the bot does nothing when
the market is closed. Click into the finished run to read what it would have bought.

After that it runs by itself, and **scheduled runs do place paper orders**.
GitHub sometimes starts scheduled runs late.

## Living with it

- **Alerts:** each day with a buy opens a GitHub issue, which GitHub emails to you
  if notifications are on. A failed run also triggers an email.
- **Change a setting:** edit `config.yaml` on GitHub and commit.
- **Pause it:** set `enabled: false` in `config.yaml`.
- **Sell something:** do it yourself in the Alpaca dashboard. If the price is still
  in a dip, the bot can buy it again later unless you remove that ticker.

Limits count dollars spent, not current value, so falling prices never free up
room for more buying.

This is a test setup, not investment advice. Good paper results do not predict
real ones.
