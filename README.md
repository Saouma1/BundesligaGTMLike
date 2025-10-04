## Task
A tiny service that fetches live soccer data, computes a GTM-style "buzz" metric for each fixture, and exposes it via one REST endpoint.
### Fetch Data

* Uses the **public OpenLigaDB API** (no API key).
* Endpoints called:

  * `GET /getbltable/{league}/{season}` – league table/positions
  * `GET /getmatchdata/{league}/{season}/{matchday}` – fixtures for the matchday
  * (Internally) also fetches prior matchdays to compute recent form/goals

### Transform

* Computes a **GTM-style metric** per fixture: **Match Buzz Score**

  ```
  buzz = 0.4 * table_proximity
       + 0.35 * recent_form
       + 0.25 * goals_recent
  ```

  * **table_proximity:** smaller position gap ⇒ higher score (normalized)
  * **recent_form:** last-5 finished matches across both teams (W=3, D=1, L=0), normalized
  * **goals_recent:** average goals per match across both teams’ last-5, normalized

### Expose API Endpoint

* Single REST endpoint:

  ```
  GET /soccer/buzz?league=bl1&matchday=6[&season=2024]
  ```

  * **Calls** OpenLigaDB
  * **Applies** the transformation/ranking
  * **Returns** clean JSON (ranked fixtures with component breakdown)

### Documentation

#### How to run it

```bash
pip install -r requirements.txt
uvicorn app:app --reload




# open http://127.0.0.1:8000/docs  (Swagger)
# optional UI: http://127.0.0.1:8000/dashboard
```





#### Example request

```
GET http://127.0.0.1:8000/soccer/buzz?league=bl1&matchday=6
```

Query params:

* `league`: league shortcut (default `bl1` = Bundesliga 1)
* `matchday`: 1..34
* `season`: season year (optional; auto-detected if omitted)

#### Example output

```json
{
  "league": "bl1",
  "season": 2025,
  "matchday": 6,
  "weights": {"table_proximity": 0.4, "recent_form": 0.35, "goals_recent": 0.25},
  "fixtures": [
    {
      "rank": 1,
      "home": {"id": "134", "name": "FC Bayern", "table_pos": 2, "form_last5": "WWDLW"},
      "away": {"id": "87", "name": "RB Leipzig", "table_pos": 3, "form_last5": "WDWWW"},
      "kickoff_utc": "2025-09-24T16:30:00Z",
      "components": {"table_proximity": 0.941, "recent_form": 0.733, "goals_recent": 0.812},
      "score": 0.83,
      "debug": {"gap": 1, "form_points_sum": 22, "gpm": 4.1}
    }
  ]
}
```
