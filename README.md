# Gabriel's 2026 Fantasy Draft Copilot

A phone-friendly live draft assistant for the Sleeper league **Premier Gridiron Association**.

## What it does

- Finds Sleeper user `Gabepvm3` and the 2026 league automatically.
- Reads the live Sleeper draft board every few seconds.
- Automatically removes drafted players.
- Identifies your draft slot and upcoming snake picks.
- Pulls current PPR expert rankings from public ranking pages, with CSV fallback.
- Scores each available player using:
  - expert consensus rank
  - ADP/value relative to the current pick
  - chance the player survives to your next pick
  - roster construction / starter needs
  - positional scarcity / tier drop
  - a custom boost for your **+0.5 TE reception premium**
  - injury-status penalties from Sleeper
- Gives a top recommendation plus an explanation.

## Run locally in VS Code

1. Install Python 3.11+.
2. Open this folder in VS Code.
3. Open a terminal in this folder.
4. Create a virtual environment:

```bash
python -m venv .venv
```

5. Activate it:

macOS/Linux:
```bash
source .venv/bin/activate
```

Windows PowerShell:
```powershell
.venv\Scripts\Activate.ps1
```

6. Install dependencies:

```bash
pip install -r requirements.txt
```

7. Start the app:

```bash
streamlit run app.py
```

Open the local URL Streamlit prints.

## Use it on your phone today

### Option A — same Wi-Fi

Run:

```bash
streamlit run app.py --server.address 0.0.0.0
```

Find your computer's local IP and visit `http://YOUR-IP:8501` from your phone while both devices are on the same Wi-Fi.

### Option B — best for draft day: Streamlit Community Cloud

1. Put this folder in a GitHub repository.
2. Sign in to Streamlit Community Cloud.
3. Create a new app from the repo.
4. Set the main file to `app.py`.
5. Deploy.
6. Save the resulting URL to your phone home screen.

No Sleeper API key is required because Sleeper's public API is read-only.

## Ranking CSV fallback

If an expert site changes its page layout, upload your own CSV from the sidebar. Required columns:

```text
player_name,position,rank
```

Optional:

```text
adp
```

A template is in `data/manual_rankings_template.csv`.

## Your league assumptions

The app discovers the exact roster positions from Sleeper. The scoring logic is tuned for the information supplied:

- 12 teams
- full PPR
- TE reception bonus +0.50 (1.5 PPR for TE receptions)
- 4-point passing TDs
- long-TD bonuses
- yardage-game bonuses
- draft slot #10 at the time this project was created

## Important pre-draft test

Before August 15, run at least one Sleeper mock draft and keep this app open beside it. Confirm that:

1. picks disappear automatically;
2. your own picks populate correctly;
3. your next-pick number is correct;
4. the top-30 player board looks sensible;
5. the expert ranking refresh works from wherever the app is hosted.

If ranking scraping ever breaks, use the CSV upload fallback instead of debugging during the real draft.
