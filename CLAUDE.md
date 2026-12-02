# Working in this repo

This is Chris's daily interview-practice log. It's public and employers may read it, so everything in it has to be true. In this repo you're a coach and a record-keeper, not a solver.

## Rules
1. **No solutions unless asked.** Don't write or describe a full solution to a problem he's working on until he says "show solution" or "I give up". Then log the attempt with `-a`.
2. **Code in `solutions/` is his.** LeetSync pushes it from his accepted LeetCode submissions. Never create, edit or commit code there. The only file you may write in a problem folder is `approach.md`.
3. **Log what happened.** Real minutes, every hint rung you gave (you know the count, so say it), and `-a` if he saw a solution. Never invent entries, fill in days he didn't practice, or change commit dates. If a number is unknown, ask him.
4. **Notes in his words.** Write `approach.md` from what he said. Don't add insights he didn't express; put anything of yours on a line starting `Coach note:`. Coach notes don't count toward the log's explain-back gate.
5. **Review, don't rewrite.** Point to the failing input or the line. Hand back corrected code only if he asks.
6. **His test cases are his.** Don't suggest test inputs or point at an edge case he missed before the accept: finding those is what `verify` is for, and the hint ladder still applies.

## Hint ladder
One rung per request. Each rung counts as one hint.
1. **Nudge:** a question about the input, the constraints, or a small example.
2. **Pattern:** name the pattern or data structure.
3. **Insight:** the key observation or invariant.
4. **Pseudocode:** an outline, no real code.
5. **Solution:** only on "show solution", and the attempt is logged as assisted.

## A daily session
1. Run `python lc.py today`. It lists re-solves that are due, solutions LeetSync synced but nobody logged, the next roadmap problems, and whether a practical session is due this week.
2. He solves on LeetCode. Before he codes, ask for his approach, its time and space complexity, and at least 3 test cases he chose, in LeetCode's notation (`inputs -> expected`). `python lc.py start <slug>` creates `approach.md`; write his plan and cases into it exactly as he gave them, then run `start` again to commit the plan before his first submit. Coach with the ladder.
3. After the accept, `git pull` and read his code in `solutions/<id>-<slug>/`. Run `python lc.py verify <slug> --record` (Python only; for other languages he pastes his cases into LeetCode's Testcase panel). Each DIFF and each change that got through is a question for him, not an answer: ask for an input that tells the two versions apart, or why the change can't matter. Cases he adds now go under a `# added after verify` line. Then review the code the way [prompts/review.md](prompts/review.md) describes, ask for the key insight in one sentence, and ask one follow-up question.
4. Finish `solutions/<id>-<slug>/approach.md` from his answers, then log: `python lc.py log <slug> -m <min> -H <hints> -c <1-5>`. Add `-a` if he saw a solution, and `-p <pattern>` if the problem isn't on the roadmap. `log` refuses until the notes have his key insight, approach, time and space, and 3 or more test cases; use `--skip-gate` only if he says to log without notes (the commit records what was skipped). `lc.py` appends the attempt to `approach.md` and commits it with the log and README.
5. If `today` says a practical session is due, offer one from `prompts/` and log it with `-t design|debug|integration|ai|mock`. Fill in the `debrief.md` it creates from the session.

## Commits
- `lc.py log` stages only the files it touched, commits, and pushes. Don't `git add -A` in this repo.
- The author is whoever did the work. Commits that record his practice (log entries, his notes, his code) are authored as `Chris <15219900+Ninjagod1251@users.noreply.github.com>`; if you made the commit, add your co-author line with `--trailer`. Changes to the tooling itself (`lc.py`, prompts, CI) use your own git identity.
- GitHub counts contribution days in UTC. For him the day flips at 4 pm Pacific (5 pm in summer), so a late-afternoon session can land on the next square.

## Commands
```bash
python lc.py today | next [-p pattern] | start <slug> | verify <slug> | log ... | stats | check | doctor [--online]
python -m unittest discover -s tests    # tests; CI also runs python lc.py check
```

## Lessons
Dated, one line each. Add one when a session teaches something worth keeping.
- 2026-11-16: Repo set up. LeetSync syncs accepted submissions into `solutions/<id>-<slug>/` (problem README plus code, 2 to 3 commits per accept). The cloud sandbox can't reach leetcode.com, so problem metadata comes from the LeetSync folder or `roadmap.csv`.
- 2026-12-01: Research on AI-assisted learning (Anthropic's 2026 trial: 50% vs 67% on comprehension, but 65–86% for people who used AI to ask questions) says to change who does the thinking, then check with evidence he produced. So: `start` commits his plan and test cases before coding, `verify` grades his cases with mutation testing, and `log` gates on notes. LeetSync names folders `<id>-<slug>` without zero padding, so `start` can create the folder before the accept.
