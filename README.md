# Multi Fest AI

- `index.html` – the website (reads `events.json` every 15 min, plus Supabase)
- `events.json` – written by the collector
- `auto-update/update_events.py`, `sources.json` – the collector
- `auto-update/supabase_setup.sql` – run once in the Supabase SQL editor
- `.github/workflows/update-events.yml` – runs the collector every 6 hours

Secrets (GitHub → Settings → Secrets): SUPABASE_URL, SUPABASE_SERVICE_KEY, and optionally ANTHROPIC_API_KEY, IG_USER_ID, IG_TOKEN, FB_TOKEN.
