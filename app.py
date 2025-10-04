from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import JSONResponse, HTMLResponse
import requests
from typing import Dict, Any, List, Tuple
from datetime import datetime, timezone

app = FastAPI(title="Match Buzz Rank", version="1.0.0")

OPENLIGA_BASE = "https://api.openligadb.de"

# ---------------- Core data helpers ----------------

def get_current_season(league: str) -> int:
    """Try to infer the current season for a league; fall back to current year."""
    try:
        r = requests.get(f"{OPENLIGA_BASE}/getavailableleagues", timeout=20)
        r.raise_for_status()
        leagues = r.json()
        for lg in leagues:
            if str(lg.get("leagueShortcut", "")).lower() == league.lower():
                return int(lg.get("leagueSeason", datetime.now().year))
    except Exception:
        pass
    return datetime.now().year

def get_table(league: str, season: int) -> Dict[str, int]:
    """Return {teamId: position} for the league table (1 = top)."""
    url = f"{OPENLIGA_BASE}/getbltable/{league}/{season}"
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    table = r.json()
    pos_by_id = {}
    for row in table:
        team = row.get("teamInfoId")
        pos = row.get("place")
        if team is not None and pos is not None:
            pos_by_id[str(team)] = int(pos)
    return pos_by_id

def get_matches_upto(league: str, season: int, matchday: int) -> List[Dict[str, Any]]:
    """All finished matches up to and including a given matchday (for form/goals)."""
    matches = []
    for md in range(1, matchday + 1):
        url = f"{OPENLIGA_BASE}/getmatchdata/{league}/{season}/{md}"
        r = requests.get(url, timeout=20)
        r.raise_for_status()
        matches.extend(r.json())
    return matches

def last_n_results(team_id: str, matches: List[Dict[str, Any]], n: int, cutoff_matchday: int) -> Tuple[List[str], int, int, int]:
    """
    Return (sequence, points, goals_for, goals_against) for last N finished matches
    BEFORE the target matchday. sequence like ['W','D','L'] (most-recent first)
    """
    seq = []
    pts = gf = ga = 0
    relevant = []
    for m in matches:
        group = m.get("group", {}).get("groupOrderID")
        if group is None or int(group) >= cutoff_matchday:
            continue
        if str(m.get("matchIsFinished")).lower() != "true":
            continue
        home = m.get("team1", {}).get("teamId")
        away = m.get("team2", {}).get("teamId")
        if str(home) != team_id and str(away) != team_id:
            continue
        relevant.append(m)

    def mtime(m):
        dt = m.get("matchDateTimeUTC") or m.get("matchDateTime")
        try:
            return datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)

    relevant.sort(key=mtime, reverse=True)

    for m in relevant[:n]:
        res = m.get("matchResults", [])
        final = None
        for r in res:
            if r.get("resultTypeID") == 2:
                final = r
        if final is None and res:
            final = res[-1]
        if final is None:
            continue

        home_id = str(m.get("team1", {}).get("teamId"))
        away_id = str(m.get("team2", {}).get("teamId"))
        hg = int(final.get("pointsTeam1", 0))
        ag = int(final.get("pointsTeam2", 0))

        if team_id == home_id:
            gf += hg; ga += ag
            if hg > ag: seq.append('W'); pts += 3
            elif hg == ag: seq.append('D'); pts += 1
            else: seq.append('L')
        elif team_id == away_id:
            gf += ag; ga += hg
            if ag > hg: seq.append('W'); pts += 3
            elif ag == hg: seq.append('D'); pts += 1
            else: seq.append('L')

    return (seq, pts, gf, ga)

def normalize(x: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 0.0
    v = (x - lo) / (hi - lo)
    return 0.0 if v < 0 else 1.0 if v > 1 else v

# ---------------- API: JSON endpoint ----------------

@app.get("/soccer/buzz")
def soccer_buzz(
    league: str = Query("bl1", description="League shortcut, e.g. bl1 for Bundesliga"),
    matchday: int = Query(None, description="Matchday (1..34). If omitted, uses 1."),
    season: int = Query(None, description="Season year, defaults to current.")
):
    """
    Returns ranked fixtures for a given matchday with a 'buzz' score:
    buzz = 0.4 * table_proximity + 0.35 * recent_form + 0.25 * goals_per_match_recent
    """
    # Validate inputs
    if season is None:
        season = get_current_season(league)
    if season < 1900 or season > 2100:
        raise HTTPException(status_code=400, detail="Invalid season. Use a year like 2024, or omit to auto-detect.")

    if matchday is None:
        matchday = 1
    if not (1 <= matchday <= 40):
        raise HTTPException(status_code=400, detail="Invalid matchday. Use 1..34 for Bundesliga.")

    # Fetch upstream data with clearer errors
    try:
        table_pos = get_table(league, season)
        all_matches_to_md = get_matches_upto(league, season, matchday)
        url_md = f"{OPENLIGA_BASE}/getmatchdata/{league}/{season}/{matchday}"
        r = requests.get(url_md, timeout=20)
        r.raise_for_status()
        fixtures = r.json()
    except requests.HTTPError as e:
        txt = e.response.text[:200] if e.response is not None else str(e)
        raise HTTPException(status_code=502, detail=f"Upstream API error: {txt}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal error: {e}")

    # Compute buzz for each fixture
    results = []
    for m in fixtures:
        home = m.get("team1", {})
        away = m.get("team2", {})
        home_id = str(home.get("teamId"))
        away_id = str(away.get("teamId"))
        home_name = home.get("teamName")
        away_name = away.get("teamName")

        pos_h = table_pos.get(home_id, None)
        pos_a = table_pos.get(away_id, None)

        # Component 1: table proximity (smaller gap => higher buzz)
        if pos_h is None or pos_a is None:
            table_prox = 0.5
            gap = None
        else:
            gap = abs(pos_h - pos_a)
            table_prox = normalize(17 - gap, 0, 17)  # ~18 teams in BL1

        # Components 2–3: recent form & goals per match (last 5 each before current MD)
        seq_h, pts_h, gf_h, ga_h = last_n_results(home_id, all_matches_to_md, 5, matchday)
        seq_a, pts_a, gf_a, ga_a = last_n_results(away_id, all_matches_to_md, 5, matchday)

        form_points = pts_h + pts_a                    # 0..30
        recent_form = normalize(form_points, 0, 30)

        total_games = max(1, len(seq_h) + len(seq_a))  # avoid div-by-zero
        gpm = (gf_h + ga_h + gf_a + ga_a) / total_games
        goals_recent = normalize(gpm, 1.0, 5.0)        # typical 1..5

        score = 0.4 * table_prox + 0.35 * recent_form + 0.25 * goals_recent

        results.append({
            "home": {"id": home_id, "name": home_name, "table_pos": pos_h, "form_last5": "".join(seq_h)},
            "away": {"id": away_id, "name": away_name, "table_pos": pos_a, "form_last5": "".join(seq_a)},
            "kickoff_utc": m.get("matchDateTimeUTC") or m.get("matchDateTime"),
            "components": {
                "table_proximity": round(table_prox, 3),
                "recent_form": round(recent_form, 3),
                "goals_recent": round(goals_recent, 3)
            },
            "score": round(score, 3),
            "debug": {"gap": gap, "form_points_sum": form_points, "gpm": round(gpm, 3)}
        })

    results.sort(key=lambda x: x["score"], reverse=True)
    for i, item in enumerate(results, start=1):
        item["rank"] = i

    return JSONResponse(content={
        "league": league,
        "season": season,
        "matchday": matchday,
        "weights": {"table_proximity": 0.4, "recent_form": 0.35, "goals_recent": 0.25},
        "fixtures": results
    }, status_code=200)

# ---------------- UI: lightweight dashboard ----------------

DASHBOARD_HTML = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Match Buzz Rank</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;background:#0b1020;color:#e7ebf0;margin:0}
    header{padding:20px 24px;border-bottom:1px solid #1b2440}
    h1{margin:0;font-size:22px}
    .wrap{max-width:1100px;margin:0 auto;padding:20px 24px}
    .card{background:#0f1630;border:1px solid #1b2440;border-radius:12px;padding:16px;margin-top:16px}
    label{display:block;margin:8px 0 4px;color:#b9c2d0}
    input,select{background:#0b1020;border:1px solid #2a355e;color:#e7ebf0;border-radius:8px;padding:10px;width:100%}
    button{background:#3758f9;border:0;color:#fff;border-radius:10px;padding:10px 14px;font-weight:600;cursor:pointer}
    button:disabled{opacity:.6;cursor:not-allowed}
    table{width:100%;border-collapse:collapse;margin-top:10px}
    th,td{border-bottom:1px solid #1b2440;padding:10px;text-align:left}
    th{color:#9fb3d7;font-weight:600}
    .sub{color:#9fb3d7;font-size:12px}
    .pill{display:inline-block;border:1px solid #2a355e;border-radius:999px;padding:2px 8px;font-size:12px;color:#c7d2f9}
    .row:hover{background:#0b1226}
    .grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:8px}
    @media (max-width: 720px){.grid{grid-template-columns:1fr}}
  </style>
</head>
<body>
  <header><h1>Match Buzz Rank</h1><div class="sub">Bundesliga example · buzz = 0.4·table + 0.35·form + 0.25·goals</div></header>
  <div class="wrap">
    <div class="card">
      <div class="grid">
        <div>
          <label>League shortcut</label>
          <input id="league" value="bl1" />
        </div>
        <div>
          <label>Matchday (1..34)</label>
          <input id="matchday" type="number" value="6" min="1" max="34" />
        </div>
        <div>
          <label>Season (year, optional)</label>
          <input id="season" type="number" placeholder="e.g., 2024" />
        </div>
      </div>
      <div style="margin-top:12px"><button id="go">Compute Buzz</button></div>
    </div>

    <div id="out" class="card" style="display:none">
      <div id="meta" class="sub"></div>
      <table id="tbl">
        <thead>
          <tr>
            <th>Rank</th>
            <th>Fixture</th>
            <th>Kickoff (UTC)</th>
            <th>Table</th>
            <th>Form</th>
            <th class="sub">Table</th>
            <th class="sub">Form</th>
            <th class="sub">Goals</th>
            <th>Buzz</th>
          </tr>
        </thead>
        <tbody></tbody>
      </table>
    </div>

    <div id="err" class="card" style="display:none;color:#f6b4b4;border-color:#5b2030;background:#1a0e14"></div>
  </div>

<script>
async function fetchBuzz() {
  const btn = document.getElementById('go');
  btn.disabled = true;
  document.getElementById('err').style.display = 'none';

  const league = document.getElementById('league').value || 'bl1';
  const md = document.getElementById('matchday').value || '1';
  const season = document.getElementById('season').value;

  let url = `/soccer/buzz?league=${encodeURIComponent(league)}&matchday=${encodeURIComponent(md)}`;
  if (season) url += `&season=${encodeURIComponent(season)}`;

  try {
    const r = await fetch(url);
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || 'Failed');

    // fill meta
    document.getElementById('out').style.display = 'block';
    document.getElementById('meta').textContent =
      `League: ${data.league} · Season: ${data.season} · Matchday: ${data.matchday}`;

    // fill rows
    const tb = document.querySelector('#tbl tbody');
    tb.innerHTML = '';
    for (const fx of data.fixtures) {
      const tr = document.createElement('tr');
      tr.className = 'row';
      const tableSpan = `${fx.home.table_pos ?? '-'} vs ${fx.away.table_pos ?? '-'}`;
      const formSpan = `${fx.home.form_last5 || ''} / ${fx.away.form_last5 || ''}`;

      tr.innerHTML = `
        <td>${fx.rank}</td>
        <td><div><strong>${fx.home.name}</strong> vs <strong>${fx.away.name}</strong></div></td>
        <td>${fx.kickoff_utc || '-'}</td>
        <td>${tableSpan}</td>
        <td>${formSpan}</td>
        <td class="sub">${fx.components.table_proximity.toFixed(2)}</td>
        <td class="sub">${fx.components.recent_form.toFixed(2)}</td>
        <td class="sub">${fx.components.goals_recent.toFixed(2)}</td>
        <td><span class="pill">${fx.score.toFixed(2)}</span></td>
      `;
      tb.appendChild(tr);
    }
  } catch (e) {
    const err = document.getElementById('err');
    err.textContent = e.message;
    err.style.display = 'block';
    document.getElementById('out').style.display = 'none';
  } finally {
    btn.disabled = false;
  }
}
document.getElementById('go').addEventListener('click', fetchBuzz);
// Auto run once
fetchBuzz();
</script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    return HTMLResponse(content=DASHBOARD_HTML)
