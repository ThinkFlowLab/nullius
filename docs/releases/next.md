**Next release**

- **Leaderboard.** Scores come from task labels (`labels.json`), compared on the tasks rows share. Saved Scoring weights stop counting: `scoring.json` is no longer read and is kept where it is. The Scoring view is gone; `task_parts` in a benchmark definition no longer has an effect: `nullius standard check` warns, the definition still loads. `/api/leaderboard/comparison` is gone: choose versions with `hide_version` on `/api/leaderboard`.
