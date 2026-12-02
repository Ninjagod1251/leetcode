#!/usr/bin/env python3
"""lc: a small CLI for a daily interview-practice log.

  python lc.py today                  re-solves due, unlogged solutions, next problems
  python lc.py next [-n 5] [-p graphs]
  python lc.py start two-sum -e       approach, complexity and test cases, committed before coding
  python lc.py verify two-sum         run your test cases against small changes to your accepted code
  python lc.py log two-sum -m 18 -H 0 -c 4 --note "store complement -> index while scanning"
  python lc.py log rate-limiter --track design -m 60 -c 3 --note "..."
  python lc.py stats                  rebuild the README stats block
  python lc.py check                  validate the data files (CI runs this)
  python lc.py doctor [--online]      check setup; --online verifies roadmap.csv against LeetCode

Standard library only (Python 3.9+). LeetSync pushes accepted solutions into solutions/;
this tool never writes code there, only approach.md notes next to it.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import csv
import datetime as dt
import html
import json
import math
import os
import re
import subprocess
import sys
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Days until the next from-scratch re-solve, indexed by "box". A clean, confident solve moves a
# problem up a box, a hint or low confidence moves it down, and seeing the solution resets it.
LADDER = [1, 3, 7, 14, 30, 60, 120]

# Tracks other than "algo" are practice sessions run from a prompt in prompts/.
TRACKS = {
    "algo": "",
    "design": "prompts/code-design.md",
    "debug": "prompts/bug-squash.md",
    "integration": "prompts/integration.md",
    "ai": "prompts/ai-assisted.md",
    "mock": "prompts/mock-interview.md",
}
TRACK_NAMES = {
    "design": "Code design",
    "debug": "Bug squash",
    "integration": "Integration",
    "ai": "AI-assisted",
    "mock": "Mock interview",
}
PATTERNS = {
    "hashing": "Arrays & Hashing",
    "two-pointers": "Two Pointers",
    "sliding-window": "Sliding Window",
    "prefix-sum": "Prefix Sum",
    "stack": "Stack",
    "binary-search": "Binary Search",
    "linked-list": "Linked List",
    "trees": "Trees",
    "tries": "Tries",
    "heap": "Heap / Priority Queue",
    "intervals": "Intervals",
    "backtracking": "Backtracking",
    "graphs": "Graphs",
    "graphs-advanced": "Union-Find, Dijkstra, MST",
    "dp-1d": "1-D Dynamic Programming",
    "dp-2d": "2-D Dynamic Programming",
    "greedy": "Greedy",
    "design": "Data Structure Design",
}
DIFFICULTIES = ("Easy", "Medium", "Hard")
# File types LeetSync writes for an accepted submission.
CODE_EXTS = {".py", ".java", ".cpp", ".cc", ".c", ".cs", ".js", ".ts", ".go", ".rs", ".kt",
             ".swift", ".rb", ".scala", ".php", ".dart", ".ex", ".erl", ".rkt"}
MIN_CASES = 3  # test cases the notes need before an attempt can be logged
LOG_FIELDS = ["date", "track", "id", "slug", "title", "difficulty", "pattern", "kind",
              "minutes", "hints", "assisted", "confidence", "box", "next_review", "note"]
ROADMAP_FIELDS = ["order", "pattern", "id", "slug", "title", "difficulty"]
STATS_START = "<!-- lc:stats:start -->"
STATS_END = "<!-- lc:stats:end -->"
DEFAULT_CONFIG = {
    "leetcode_username": "",
    "timezone": "America/Los_Angeles",
    "solutions_dir": "solutions",
    "auto_push": True,
}


class LcError(Exception):
    """A problem the user can fix. Printed without a traceback."""


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def write_text(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


# ---------------------------------------------------------------- data files

def load_config(root: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    path = root / "lc.config.json"
    if path.exists():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    return cfg


def local_today(cfg: dict) -> dt.date:
    """Today's date in the configured time zone (falls back to the machine's clock)."""
    tz = cfg.get("timezone")
    if tz:
        try:
            from zoneinfo import ZoneInfo  # Windows needs the tzdata package for this
            return dt.datetime.now(ZoneInfo(tz)).date()
        except Exception:
            pass
    return dt.date.today()


def load_roadmap(root: Path) -> list[dict]:
    path = root / "roadmap.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_log(root: Path) -> list[dict]:
    path = root / "log.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_log(root: Path, row: dict) -> None:
    path = root / "log.csv"
    fresh = not path.exists() or path.stat().st_size == 0
    if not fresh and not path.read_bytes().endswith(b"\n"):
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n")
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS, lineterminator="\n")
        if fresh:
            writer.writeheader()
        writer.writerow(row)


# ---------------------------------------------------------------- problem metadata

def parse_slug(text: str) -> str:
    """Accept a slug, a LeetCode URL, or a LeetSync folder name like '1-two-sum'."""
    text = text.strip()
    m = re.search(r"leetcode\.(?:com|cn)/problems/([a-z0-9-]+)", text)
    if m:
        return m.group(1)
    m = re.fullmatch(r"\d+-([a-z0-9-]+)/?", text)
    if m:
        return m.group(1)
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def problem_dirs(root: Path, cfg: dict) -> dict[str, tuple[str, Path]]:
    """Map slug -> (problem number, folder) for every solutions/<id>-<slug>/ folder."""
    base = root / cfg["solutions_dir"]
    found = {}
    if base.is_dir():
        for child in sorted(base.iterdir()):
            m = re.fullmatch(r"(\d+)-([a-z0-9-]+)", child.name)
            if child.is_dir() and m:
                found[m.group(2)] = (m.group(1), child)
    return found


def solution_files(folder: Path) -> list[Path]:
    """Accepted code LeetSync wrote (<slug>.<ext>), one file per language used."""
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix in CODE_EXTS)


def is_synced(folder: Path) -> bool:
    """LeetSync has pushed an accept here. A folder holding only approach.md is a plan."""
    return (folder / "README.md").exists() or bool(solution_files(folder))


def leetsync_dirs(root: Path, cfg: dict) -> dict[str, tuple[str, Path]]:
    """Map slug -> (problem number, folder) for folders LeetSync created."""
    return {slug: v for slug, v in problem_dirs(root, cfg).items() if is_synced(v[1])}


def parse_leetsync_readme(folder: Path) -> tuple[str, str] | None:
    """LeetSync's README.md starts with the title link and a difficulty badge."""
    path = folder / "README.md"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    title = re.search(r'<h2><a href="https://leetcode\.com/problems/[^"]*">(.*?)</a></h2>', text)
    difficulty = re.search(r"alt='Difficulty: (Easy|Medium|Hard)'", text)
    if not title:
        return None
    return html.unescape(title.group(1)).strip(), difficulty.group(1) if difficulty else ""


def fetch_leetcode(slug: str, timeout: float = 8) -> dict | None:
    """Public problem metadata from LeetCode's GraphQL endpoint (no login needed)."""
    if os.environ.get("LC_OFFLINE"):
        return None
    query = ("query q($titleSlug: String!) { question(titleSlug: $titleSlug) "
             "{ questionFrontendId title difficulty topicTags { slug } } }")
    body = json.dumps({"query": query, "variables": {"titleSlug": slug}}).encode()
    request = urllib.request.Request(
        "https://leetcode.com/graphql", data=body,
        headers={"Content-Type": "application/json",
                 "Referer": f"https://leetcode.com/problems/{slug}/",
                 "User-Agent": "Mozilla/5.0 (lc.py practice log)"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            question = json.load(response)["data"]["question"]
    except Exception:
        return None
    if not question:
        return None
    return {"id": question["questionFrontendId"], "title": question["title"],
            "difficulty": question["difficulty"],
            "tags": [t["slug"] for t in question.get("topicTags") or []]}


def resolve_problem(root: Path, cfg: dict, slug: str, args) -> dict:
    """Problem number, title and difficulty: LeetSync folder > roadmap > LeetCode > flags."""
    info = {"id": "", "title": "", "difficulty": "", "pattern": ""}
    for p in load_roadmap(root):
        if p["slug"] == slug:
            info.update(id=p["id"], title=p["title"], difficulty=p["difficulty"],
                        pattern=p["pattern"])
    synced = problem_dirs(root, cfg).get(slug)
    if synced:
        info["id"] = synced[0]  # LeetSync's (or start's) folder name wins over the roadmap
        meta = parse_leetsync_readme(synced[1])
        if meta:
            info["title"] = meta[0] or info["title"]
            info["difficulty"] = meta[1] or info["difficulty"]
    if not (info["id"] and info["title"] and info["difficulty"]):
        remote = fetch_leetcode(slug)
        if remote:
            for key in ("id", "title", "difficulty"):
                info[key] = info[key] or remote[key]
    for key in ("id", "title", "difficulty", "pattern"):
        value = getattr(args, key, None)
        if value:
            info[key] = value
    if not info["title"]:
        info["title"] = slug.replace("-", " ").title()
    return info


# ---------------------------------------------------------------- scheduling and streaks

def next_box(prev_box: int | None, hints: int, assisted: bool, confidence: int) -> int:
    """Leitner-style box for the next re-solve. prev_box is None on a first solve."""
    if assisted:
        return 0
    shaky = hints > 0 or confidence <= 2
    if prev_box is None:
        if shaky:
            return 1
        return 3 if confidence >= 4 else 2
    if shaky:
        return max(prev_box - 1, 0)
    if confidence >= 4:
        return min(prev_box + 1, len(LADDER) - 1)
    return prev_box


def run_ending_at(days: set[dt.date], day: dt.date) -> int:
    count = 0
    while day in days:
        count += 1
        day -= dt.timedelta(days=1)
    return count


def longest_run(days: set[dt.date]) -> int:
    best = 0
    for day in days:
        if day - dt.timedelta(days=1) not in days:  # first day of a run
            length = 0
            while day + dt.timedelta(days=length) in days:
                length += 1
            best = max(best, length)
    return best


def practice_days(rows: list[dict]) -> set[dt.date]:
    return {dt.date.fromisoformat(r["date"]) for r in rows}


def latest_algo(rows: list[dict]) -> dict[str, dict]:
    latest = {}
    for row in rows:
        if row["track"] == "algo":
            latest[row["slug"]] = row
    return latest


def due_reviews(rows: list[dict], today: dt.date) -> list[dict]:
    due = [r for r in latest_algo(rows).values()
           if r["next_review"] and dt.date.fromisoformat(r["next_review"]) <= today]
    return sorted(due, key=lambda r: (r["next_review"], int(r["box"] or 0)))


def next_problems(roadmap: list[dict], rows: list[dict], n: int = 3,
                  pattern: str | None = None, synced: set[str] = frozenset()) -> list[dict]:
    done = set(latest_algo(rows)) | set(synced)  # synced = solved, even if not logged yet
    todo = [p for p in sorted(roadmap, key=lambda p: int(p["order"]))
            if p["slug"] not in done and (not pattern or p["pattern"] == pattern)]
    return todo[:n]


# ---------------------------------------------------------------- README stats

def md(text: str) -> str:
    return text.replace("|", "\\|").replace("`", "\\`")


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def bar(done: int, total: int, width: int = 10) -> str:
    filled = min(width, round(width * done / total)) if total else 0
    return "█" * filled + "░" * (width - filled)


def problem_link(row: dict, cfg: dict) -> str:
    if row["track"] == "algo":
        return (f"[{row['id']}. {md(row['title'])}]"
                f"(https://leetcode.com/problems/{row['slug']}/)")
    folder = f"practical/{row['date']}-{row['track']}-{row['slug']}/debrief.md"
    return f"[{md(row['title'])}]({folder})"


def render_stats(root: Path, cfg: dict) -> str:
    """Deterministic for a given log, so CI can check the README is current."""
    rows = load_log(root)
    roadmap = load_roadmap(root)
    algo = [r for r in rows if r["track"] == "algo"]
    days = practice_days(rows)
    last = max(days) if days else None

    first_try = {}
    for r in algo:
        first_try.setdefault(r["slug"], r)
    solved = latest_algo(rows)
    by_difficulty = Counter(r["difficulty"] for r in solved.values())
    clean_first = sum(1 for r in first_try.values() if r["hints"] == "0" and r["assisted"] == "0")
    resolves = [r for r in algo if r["kind"] == "review"]
    retained = {r["slug"] for r in resolves if r["hints"] == "0" and r["assisted"] == "0"}
    sessions = Counter(r["track"] for r in rows if r["track"] != "algo")

    out = []
    user = cfg.get("leetcode_username")
    if user:
        out += [f"[![LeetCode stats](https://leetcard.jacoblin.cool/{user}?ext=heatmap)]"
                f"(https://leetcode.com/u/{user}/)", ""]
    if last:
        out.append(f"- **Streak:** {plural(run_ending_at(days, last), 'day')} as of {last} "
                   f"(longest {longest_run(days)}) · **Practice days:** {len(days)}")
    else:
        out.append("- **Streak:** not started yet · **Practice days:** 0")
    no_hint = f"{round(100 * clean_first / len(first_try))}%" if first_try else "n/a"
    out.append(f"- **Problems logged:** {len(solved)} ({by_difficulty['Easy']} Easy · "
               f"{by_difficulty['Medium']} Medium · {by_difficulty['Hard']} Hard) · "
               f"**Solved first try without hints:** {no_hint}")
    out.append(f"- **Re-solves:** {len(resolves)} · "
               f"**Retained** (solved again cleanly): {len(retained)}")
    out.append("- **Practical sessions:** " + " · ".join(
        f"{name} {sessions[key]}" for key, name in TRACK_NAMES.items()))
    out += ["", "| Pattern | Roadmap progress |", "|---|---|"]

    pattern_of = {p["slug"]: p["pattern"] for p in roadmap}
    total = Counter(p["pattern"] for p in roadmap)
    done = Counter(pattern_of.get(slug) or r["pattern"] for slug, r in solved.items())
    for key in list(PATTERNS) + sorted(set(done) - set(PATTERNS)):
        if total[key]:
            out.append(f"| {PATTERNS.get(key, key)} | {bar(done[key], total[key])} "
                       f"{done[key]}/{total[key]} |")
        elif done[key]:
            out.append(f"| {md(PATTERNS.get(key, key))} | {done[key]} solved (off roadmap) |")

    out += ["", "**Recent**", "",
            "| Date | Problem | Level / track | Pattern | Minutes | Hints |",
            "|---|---|---|---|---|---|"]
    recent = rows[-10:][::-1]
    if not recent:
        out.append("| | Nothing logged yet | | | | |")
    for r in recent:
        level = r["difficulty"] if r["track"] == "algo" else TRACK_NAMES[r["track"]]
        if r["kind"] == "review":
            level += " · re-solve"
        hints = r["hints"] + (" + saw solution" if r["assisted"] == "1" else "")
        pattern = PATTERNS.get(r["pattern"], r["pattern"]) if r["track"] == "algo" else ""
        out.append(f"| {r['date']} | {problem_link(r, cfg)} | {level} | {md(pattern)} | "
                   f"{r['minutes']} | {hints if r['track'] == 'algo' else ''} |")
    return "\n".join(out)


def stats_block(root: Path, cfg: dict) -> str:
    return f"{STATS_START}\n{render_stats(root, cfg)}\n{STATS_END}"


def write_readme_stats(root: Path, cfg: dict) -> bool:
    path = root / "README.md"
    text = read_text(path)
    if STATS_START not in text or STATS_END not in text:
        raise LcError(f"README.md needs the markers {STATS_START} and {STATS_END}")
    pattern = re.escape(STATS_START) + r".*?" + re.escape(STATS_END)
    updated = re.sub(pattern, lambda _: stats_block(root, cfg), text, count=1, flags=re.S)
    if updated != text:
        write_text(path, updated)
        return True
    return False


# ---------------------------------------------------------------- notes files

def render_template(root: Path, name: str, values: dict) -> str:
    text = read_text(root / "templates" / name)
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


def attempt_row(row: dict) -> str:
    hints = row["hints"] + (" + saw solution" if row["assisted"] == "1" else "")
    return (f"| {row['date']} | {row['kind']} | {row['minutes']} | {hints} | "
            f"{row['confidence']}/5 | {row['next_review']} |")


INSIGHT_PLACEHOLDER = ("<!-- One or two sentences, in my own words: "
                       "the observation that makes it work. -->")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
CASES_RE = re.compile(r"^[ \t]*```cases[ \t]*\n(.*?)^[ \t]*```", re.S | re.M)
ARG_NAME_RE = re.compile(r"(^|,)\s*[A-Za-z_]\w*\s*=(?!=)\s*")  # "nums = [1,2], k = 3" -> "[1,2],3"
COACH_RE = re.compile(r"^\W*coach note:", re.I)
NO_EXPECTED = object()  # a test case written without "-> expected"


def approach_file(root: Path, cfg: dict, pid: str, slug: str) -> Path:
    return root / cfg["solutions_dir"] / f"{pid}-{slug}" / "approach.md"


def ensure_approach(root: Path, cfg: dict, info: dict, note: str = "") -> Path:
    """The problem's approach.md, created from the template if it's missing.
    A note fills the key insight while it's still the template's placeholder."""
    path = approach_file(root, cfg, info["id"], info["slug"])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, render_template(root, "approach.md", {
            "id": info["id"], "title": info["title"], "slug": info["slug"],
            "difficulty": info["difficulty"],
            "pattern": PATTERNS.get(info["pattern"], info["pattern"]),
            "insight": note or INSIGHT_PLACEHOLDER}))
    elif note:
        text = read_text(path)
        if INSIGHT_PLACEHOLDER in text:
            write_text(path, text.replace(INSIGHT_PLACEHOLDER, note, 1))
    return path


def note_sections(text: str) -> dict[str, str]:
    """'## Heading' (lowercased) -> the text under it."""
    found, current = {}, None
    for line in text.split("\n"):
        m = re.match(r"##\s+(.*?)\s*$", line)
        if m:
            current = m.group(1).lower()
            found[current] = []
        elif current is not None:
            found[current].append(line)
    return {heading: "\n".join(lines) for heading, lines in found.items()}


def his_words(text: str) -> str:
    """What's left of a section without comments, the cases block and Coach note lines."""
    text = CASES_RE.sub("", COMMENT_RE.sub("", text))
    return "\n".join(line for line in text.split("\n")
                     if line.strip() and not COACH_RE.match(line)).strip()


def case_lines(text: str) -> list[str]:
    """The lines of the notes' ```cases block, without blanks and # comments."""
    m = CASES_RE.search(COMMENT_RE.sub("", text))
    if not m:
        return []
    return [line.strip() for line in m.group(1).split("\n")
            if line.strip() and not line.strip().startswith("#")]


def parse_case(line: str) -> tuple[list, object]:
    """'[2,7,11,15], 9 -> [0,1]' -> ([[2, 7, 11, 15], 9], [0, 1]). LeetCode writes its inputs as
    JSON, so that's the notation; 'nums = [2,7,11,15], target = 9' (as its examples show) works too.
    The '-> expected' part is optional."""
    left, arrow, right = line.rpartition("->")
    if not arrow:
        left, right = line, ""
    for inputs in (left.strip(), ARG_NAME_RE.sub(r"\1", left.strip())):
        try:
            args = json.loads("[" + inputs + "]")
            break
        except json.JSONDecodeError as exc:
            error = exc.msg
    else:
        raise LcError(f"test case `{line}`: can't read the inputs ({error}). Write them the way "
                      'LeetCode does: [1,2,3], "text", true, null')
    if not right.strip():
        return args, NO_EXPECTED
    try:
        return args, json.loads(right.strip())
    except json.JSONDecodeError as exc:
        raise LcError(f"test case `{line}`: can't read the expected value ({exc.msg})") from None


def explain_back_gaps(text: str) -> list[str]:
    """What the notes still need before an attempt can be logged. Coach notes don't count."""
    parts = note_sections(text)
    gaps = []
    if not his_words(parts.get("key insight", "")):
        gaps.append("key insight: one or two sentences on why it works")
    if not his_words(parts.get("approach", "")):
        gaps.append("approach: the steps, the way you'd say them in an interview")
    complexity = COMMENT_RE.sub("", parts.get("complexity", ""))
    for label in ("time", "space"):
        m = re.search(rf"^\W*{label}\s*:(.*)$", complexity, re.I | re.M)
        if not m or not m.group(1).strip():
            gaps.append(f"complexity: {label}")
    count = len(case_lines(text))
    if count < MIN_CASES:
        gaps.append(f"test cases: {count} of {MIN_CASES}, chosen before coding")
    return gaps


def record_verification(path: Path, line: str) -> None:
    """Add a dated result line under '## Verification', creating it above '## Attempts'."""
    lines = read_text(path).rstrip("\n").split("\n")
    if "## Verification" in lines:
        end = lines.index("## Verification") + 1
        while end < len(lines) and not lines[end].startswith("## "):
            end += 1
        while lines[end - 1].strip() == "":
            end -= 1
        lines.insert(end, line)
    else:
        at = next((i for i, text in enumerate(lines) if text.strip() == "## Attempts"), len(lines))
        lines[at:at] = ["## Verification", line, ""]
    write_text(path, "\n".join(lines) + "\n")


def update_approach(root: Path, cfg: dict, row: dict) -> Path:
    path = ensure_approach(root, cfg, row, row["note"])
    text = read_text(path)
    lines = text.rstrip("\n").split("\n")
    header = next((i for i, line in enumerate(lines) if line.startswith("| Date | Kind")), None)
    if header is None:
        lines += ["", "## Attempts", "| Date | Kind | Minutes | Hints | Confidence | Next re-solve |",
                  "|---|---|---|---|---|---|"]
        header = len(lines) - 2
    end = header + 2
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    lines.insert(end, attempt_row(row))
    write_text(path, "\n".join(lines) + "\n")
    return path


def create_debrief(root: Path, row: dict) -> Path:
    folder = root / "practical" / f"{row['date']}-{row['track']}-{row['slug']}"
    path = folder / "debrief.md"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        write_text(path, render_template(root, "debrief.md", {
            "date": row["date"], "track": TRACK_NAMES[row["track"]], "title": row["title"],
            "prompt": TRACKS[row["track"]], "minutes": row["minutes"],
            "note": row["note"] or "<!-- What I'd do differently next time. -->"}))
    return path


# ---------------------------------------------------------------- git

def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True,
                              text=True)
    except FileNotFoundError:
        raise LcError("git isn't installed or isn't on PATH") from None


def git_pull(root: Path) -> None:
    if git(root, "rev-parse", "--abbrev-ref", "@{u}", check=False).returncode != 0:
        return  # not a clone, or no upstream yet
    result = git(root, "pull", "--rebase", "--autostash", "--quiet", check=False)
    if result.returncode != 0:
        print("warning: git pull failed, continuing with local files:", result.stderr.strip())


def open_editor(root: Path, path: Path) -> None:
    """Open the notes file in the editor git uses, and wait for it to close."""
    editor = git(root, "var", "GIT_EDITOR", check=False).stdout.strip()
    editor = editor or os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not editor:
        print(f"no editor configured; edit {path.relative_to(root)} by hand")
        return
    print(f"opening {path.relative_to(root)} (close the editor to commit)")
    subprocess.run(f'{editor} "{path}"', shell=True, cwd=root)


def git_commit(root: Path, paths: list[Path], message: str, push: bool) -> None:
    git(root, "add", "--", *[str(p.relative_to(root)) for p in paths])
    result = git(root, "commit", "-m", message, check=False)
    if result.returncode != 0:
        raise LcError("git commit failed:\n" + (result.stderr or result.stdout).strip())
    print("committed:", message.splitlines()[0])
    if push:
        result = git(root, "push", check=False)
        if result.returncode != 0:
            print("warning: push failed (commit is saved locally):", result.stderr.strip())
        else:
            print("pushed")


def git_dirty(root: Path, path: Path) -> bool:
    """True if the file has changes git hasn't committed (or this isn't a git repo)."""
    result = git(root, "status", "--porcelain", "--", path.relative_to(root).as_posix(),
                 check=False)
    return result.returncode != 0 or bool(result.stdout.strip())


# ---------------------------------------------------------------- verify: a mutation check
#
# A test suite is only as good as the bugs it would catch. verify makes small changes to the
# accepted code, one at a time (flip a comparison, delete a guard, nudge a constant, swap and/or),
# and runs every changed copy (a "mutant") on your own test cases. A mutant whose output differs
# on some case was caught. One that gives the same answers on every case got through: either
# there's an input you didn't think of, or the change can't matter (an "equivalent mutant").

# Names LeetCode's Python 3 environment provides without imports.
VERIFY_PRELUDE = '''
from typing import *
import bisect, collections, copy, functools, heapq, itertools, math, operator, random, re, string, sys
from bisect import *
from collections import *
from functools import *
from heapq import *
from itertools import *
from math import *


class ListNode:
    def __init__(self, val=0, next=None):
        self.val = val
        self.next = next


class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val
        self.left = left
        self.right = right
'''

# Runs in a fresh interpreter: reads {prelude, source, method, cases} on stdin, calls
# Solution().<method>(*args) once per case, prints {method, results, seconds} as JSON.
VERIFY_RUNNER = r'''
import inspect, io, json, sys, time, typing
payload = json.loads(sys.stdin.read())
real_stdout, sys.stdout = sys.stdout, io.StringIO()  # the solution may print


def done(obj):
    real_stdout.write(json.dumps(obj))
    real_stdout.flush()
    raise SystemExit(0)


ns = {"__name__": "solution"}
exec(payload["prelude"], ns)
ListNode, TreeNode = ns["ListNode"], ns["TreeNode"]
try:
    exec(compile(payload["source"], "solution.py", "exec"), ns)
except Exception as exc:
    done({"error": "%s: %s" % (type(exc).__name__, exc)})
cls = ns.get("Solution")
if not isinstance(cls, type):
    done({"error": "no class Solution in the file"})
name = payload["method"]
if not name:
    public = [k for k, v in vars(cls).items() if callable(v) and not k.startswith("_")]
    if not public:
        done({"error": "class Solution has no public method"})
    name = public[0]
fn = getattr(cls, name, None)
if fn is None:
    done({"error": "class Solution has no method %s" % name})
try:
    hints = typing.get_type_hints(fn, ns)
except Exception:
    hints = dict(getattr(fn, "__annotations__", {}))
params = list(inspect.signature(fn).parameters)[1:]
in_place = "return" in hints and hints["return"] in (None, type(None))  # "Do not return anything"


def build_list(values):
    head = None
    for value in reversed(values or []):
        head = ListNode(value, head)
    return head


def build_tree(values):
    if not values or values[0] is None:
        return None
    root = TreeNode(values[0])
    queue, i = [root], 1
    for node in queue:
        if i >= len(values):
            break
        if values[i] is not None:
            node.left = TreeNode(values[i])
            queue.append(node.left)
        i += 1
        if i < len(values) and values[i] is not None:
            node.right = TreeNode(values[i])
            queue.append(node.right)
        i += 1
    return root


def to_native(value, hint):
    if hint is ListNode:
        return build_list(value)
    if hint is TreeNode:
        return build_tree(value)
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is typing.Union:
        for arg in args:
            if arg is not type(None):
                return to_native(value, arg)
    if origin is list and args and isinstance(value, list):
        return [to_native(v, args[0]) for v in value]
    return value


def to_plain(obj, budget=[200000]):
    budget[0] -= 1
    if budget[0] < 0:
        return "..."
    if isinstance(obj, ListNode):
        values = []
        while obj is not None and len(values) < 10000:
            values.append(to_plain(obj.val))
            obj = obj.next
        return values
    if isinstance(obj, TreeNode):
        values, queue = [], [obj]
        for node in queue:
            if len(queue) > 20000:
                break
            if node is None:
                values.append(None)
            else:
                values.append(to_plain(node.val))
                queue += [node.left, node.right]
        while values and values[-1] is None:
            values.pop()
        return values
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        items = [to_plain(v) for v in obj]
        try:
            return sorted(items)
        except TypeError:
            return items
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    return repr(obj)


results, start = [], time.perf_counter()
for case in payload["cases"]:
    args = [to_native(value, hints.get(p)) for value, p in zip(case, params)] + case[len(params):]
    try:
        result = getattr(cls(), name)(*args)
        if in_place and result is None and args:
            result = args[0]
        results.append([True, to_plain(result)])
    except RecursionError:
        results.append([False, "RecursionError: maximum recursion depth exceeded"])
    except Exception as exc:
        results.append([False, "%s: %s" % (type(exc).__name__, str(exc)[:120])])
done({"method": name, "results": results, "seconds": time.perf_counter() - start})
'''

MAX_MUTANTS = 200
SWAP_BINOP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult,
              ast.Div: ast.Mult, ast.Mod: ast.FloorDiv, ast.Pow: ast.Mult, ast.LShift: ast.RShift,
              ast.RShift: ast.LShift, ast.BitAnd: ast.BitOr, ast.BitOr: ast.BitAnd,
              ast.BitXor: ast.BitAnd}
# Each comparison gets its off-by-one twin first, then its opposite.
SWAP_CMP = {ast.Lt: [ast.LtE, ast.GtE], ast.LtE: [ast.Lt, ast.Gt], ast.Gt: [ast.GtE, ast.LtE],
            ast.GtE: [ast.Gt, ast.Lt], ast.Eq: [ast.NotEq], ast.NotEq: [ast.Eq],
            ast.In: [ast.NotIn], ast.NotIn: [ast.In], ast.Is: [ast.IsNot], ast.IsNot: [ast.Is]}


def snippet(node: ast.AST, limit: int = 70) -> str:
    text = ast.unparse(node).split("\n")[0]
    return text if len(text) <= limit else text[:limit - 3] + "..."


class Mutator(ast.NodeTransformer):
    """Walks a solution in a fixed order. With target -1 it lists every change it could make;
    with target i it makes only the i-th one, so mutant i differs from the original in one place."""

    def __init__(self, source: str, target: int = -1):
        self.lines = source.split("\n")
        self.target = target
        self.count = 0
        self.sites: list[tuple[int, str]] = []

    def take(self, node: ast.AST, describe) -> bool:
        index = self.count
        self.count += 1
        if self.target < 0:
            self.sites.append((getattr(node, "lineno", 0), describe()))
        return index == self.target

    def line(self, node: ast.AST) -> str:
        text = self.lines[node.lineno - 1].strip() if 0 < node.lineno <= len(self.lines) else ""
        return text if len(text) <= 70 else text[:67] + "..."

    def delete(self, node: ast.stmt):
        what = "the whole `" + snippet(node) + "` block" if isinstance(node, ast.If) \
            else "`" + snippet(node) + "`"
        if self.take(node, lambda: f"line {node.lineno}: deleted {what}"):
            return ast.copy_location(ast.Pass(), node)
        return None

    # Only function and class bodies are mutated: not signatures, defaults or decorators.
    def visit_FunctionDef(self, node):
        node.body = [self.visit(stmt) for stmt in node.body]
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        node.body = [self.visit(stmt) for stmt in node.body]
        return node

    def visit_Expr(self, node):
        value = node.value
        if isinstance(value, ast.Constant):  # a docstring
            return node
        if isinstance(value, ast.Call):
            name = getattr(value.func, "id", None) or getattr(value.func, "attr", None)
            if name in ("print", "setrecursionlimit"):  # deleting these never changes an answer
                return node
        return self.delete(node) or self.generic_visit(node)

    def visit_Break(self, node):
        return self.delete(node) or node

    visit_Continue = visit_Break

    def visit_If(self, node):
        test = node.test
        if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) \
                and test.left.id == "__name__":
            return node  # local test code
        gone = self.delete(node)
        if gone:
            return gone
        if not isinstance(test, (ast.Compare, ast.UnaryOp)) and self.take(
                node, lambda: f"line {node.lineno}: `if {snippet(test)}:` -> "
                              f"`if not ({snippet(test)}):`"):
            node.test = ast.UnaryOp(op=ast.Not(), operand=test)
            return node
        return self.generic_visit(node)

    def visit_AugAssign(self, node):
        gone = self.delete(node)
        if gone:
            return gone
        alt = SWAP_BINOP.get(type(node.op))
        if alt and self.take(node, lambda: f"line {node.lineno}: `{snippet(node)}` -> "
                             f"`{snippet(ast.AugAssign(node.target, alt(), node.value))}`"):
            node.op = alt()
            return node
        return self.generic_visit(node)

    def visit_Compare(self, node):
        for i, op in enumerate(node.ops):
            for alt in SWAP_CMP.get(type(op), []):
                def describe(i=i, alt=alt):
                    ops = list(node.ops)
                    ops[i] = alt()
                    changed = ast.Compare(node.left, ops, node.comparators)
                    return f"line {node.lineno}: `{snippet(node)}` -> `{snippet(changed)}`"
                if self.take(node, describe):
                    node.ops = list(node.ops)
                    node.ops[i] = alt()
                    return node
        return self.generic_visit(node)

    def visit_BoolOp(self, node):
        alt = ast.Or if isinstance(node.op, ast.And) else ast.And
        if self.take(node, lambda: f"line {node.lineno}: `{snippet(node)}` -> "
                                   f"`{snippet(ast.BoolOp(alt(), node.values))}`"):
            node.op = alt()
            return node
        return self.generic_visit(node)

    def visit_BinOp(self, node):
        alt = SWAP_BINOP.get(type(node.op))
        if alt and self.take(node, lambda: f"line {node.lineno}: `{snippet(node)}` -> "
                             f"`{snippet(ast.BinOp(node.left, alt(), node.right))}`"):
            node.op = alt()
            return node
        return self.generic_visit(node)

    def visit_UnaryOp(self, node):
        if isinstance(node.op, (ast.Not, ast.USub, ast.Invert)) and self.take(
                node, lambda: f"line {node.lineno}: `{snippet(node)}` -> `{snippet(node.operand)}`"):
            return node.operand
        return self.generic_visit(node)

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "setrecursionlimit":
            return node
        if isinstance(func, ast.Name) and func.id in ("min", "max"):
            alt = "max" if func.id == "min" else "min"
            if self.take(node, lambda: f"line {node.lineno}: `{func.id}(` -> `{alt}(` in "
                                       f"`{self.line(node)}`"):
                node.func = ast.copy_location(ast.Name(alt, ast.Load()), func)
                return node
        return self.generic_visit(node)

    def visit_Constant(self, node):
        value = node.value
        if isinstance(value, bool):
            new = not value
        elif isinstance(value, int):
            new = 1 if value == 0 else 0 if value == 1 else value + 1
        else:
            return node
        if self.take(node, lambda: f"line {node.lineno}: {value!r} -> {new!r} in "
                                   f"`{self.line(node)}`"):
            return ast.copy_location(ast.Constant(new), node)
        return node


def mutation_sites(source: str) -> list[tuple[int, str]]:
    mutator = Mutator(source)
    mutator.visit(ast.parse(source))
    return mutator.sites


def mutant_source(source: str, index: int) -> str:
    tree = Mutator(source, target=index).visit(ast.parse(source))
    return ast.unparse(ast.fix_missing_locations(tree))


def run_solution(source: str, method: str | None, cases: list[list], timeout: float) -> dict:
    """Run the code in a fresh, isolated interpreter. Returns {method, results, seconds} or {error}."""
    payload = json.dumps({"prelude": VERIFY_PRELUDE, "source": source, "method": method,
                          "cases": cases})
    try:
        proc = subprocess.run([sys.executable, "-I", "-c", VERIFY_RUNNER], input=payload,
                              capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": "timed out"}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        lines = proc.stderr.strip().splitlines()
        return {"error": lines[-1] if lines else f"crashed (exit code {proc.returncode})"}


def outcome(result: list) -> tuple:
    """An output to compare across mutants: the value, or just the exception's type."""
    ok, value = result
    return (True, json.dumps(value, sort_keys=True)) if ok else (False, value.split(":")[0])


def same_answer(got, expected) -> bool:
    if isinstance(got, float) or isinstance(expected, float):
        try:
            return math.isclose(got, expected, rel_tol=1e-5, abs_tol=1e-5)
        except TypeError:
            return False
    if isinstance(got, list) and isinstance(expected, list):
        return len(got) == len(expected) and all(map(same_answer, got, expected))
    return got == expected


def any_order(got, expected) -> bool:
    """Same items in a different order, which LeetCode often accepts."""
    if not (isinstance(got, list) and isinstance(expected, list)):
        return False
    return sorted(json.dumps(x, sort_keys=True) for x in got) == \
        sorted(json.dumps(x, sort_keys=True) for x in expected)


def verify_solution(source: str, cases: list[list], method: str | None = None,
                    timeout: float | None = None) -> dict:
    """Run the original, then every mutant, on the same inputs."""
    try:
        sites = mutation_sites(source)
    except SyntaxError as exc:
        raise LcError(f"couldn't parse the solution: {exc}") from None
    base = run_solution(source, method, cases, timeout=60)
    if "error" in base:
        raise LcError(f"your accepted code didn't run here: {base['error']}")
    expected = [outcome(r) for r in base["results"]]
    limit = timeout or 2.0 + 20 * base["seconds"]
    picked = sites[:MAX_MUTANTS]

    def caught(index: int) -> bool:
        run = run_solution(mutant_source(source, index), base["method"], cases, limit)
        return "error" in run or [outcome(r) for r in run["results"]] != expected

    workers = max(1, min(8, os.cpu_count() or 2))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        hits = list(pool.map(caught, range(len(picked))))
    return {"method": base["method"], "results": base["results"], "sites": picked, "caught": hits,
            "skipped": len(sites) - len(picked)}


# ---------------------------------------------------------------- commands

def cmd_log(args, root: Path, cfg: dict) -> None:
    track = args.track
    slug = parse_slug(args.problem)
    if not slug:
        raise LcError("give a problem slug, URL, or session name")
    day = dt.date.fromisoformat(args.date) if args.date else local_today(cfg)
    if not 1 <= args.confidence <= 5:
        raise LcError("--confidence is 1 (lost) to 5 (could teach it)")
    if args.minutes < 0:
        raise LcError("--minutes can't be negative")
    if track == "algo" and args.hints is None:
        raise LcError("--hints is required: count every hint rung, 0 if none")
    hints = args.hints or 0
    if hints < 0:
        raise LcError("--hints can't be negative")
    if not args.no_pull:
        git_pull(root)  # pick up whatever LeetSync pushed since the last pull

    rows = load_log(root)
    touched = []
    gaps = []
    if track == "algo":
        info = resolve_problem(root, cfg, slug, args)
        if not info["id"]:
            raise LcError(f"couldn't find the LeetCode number for '{slug}'. "
                          "Pass --id N (the number before the title on LeetCode).")
        if info["difficulty"] and info["difficulty"] not in DIFFICULTIES:
            raise LcError(f"--difficulty must be one of {', '.join(DIFFICULTIES)}")
        # Explain-back gate: no log until the notes say, in his words, why it works.
        notes = {"id": info["id"], "slug": slug, "title": info["title"],
                 "difficulty": info["difficulty"], "pattern": info["pattern"] or "other"}
        path = approach_file(root, cfg, info["id"], slug)
        if args.edit:
            ensure_approach(root, cfg, notes, args.note or "")
            open_editor(root, path)
        elif args.note and path.exists():
            ensure_approach(root, cfg, notes, args.note)
        gaps = explain_back_gaps(read_text(path)) if path.exists() else ["no notes yet (approach.md)"]
        if gaps and not args.skip_gate:
            raise LcError(
                f"explain-back first. {path.relative_to(root).as_posix()} still needs:\n"
                + "\n".join(f"  - {gap}" for gap in gaps)
                + f"\nWrite them in your own words (add -e to open the file; python lc.py start {slug} -e"
                  " does it before coding), then log again. To log anyway, add --skip-gate; the"
                  " commit will say what was skipped.")
        previous = [r for r in rows if r["track"] == "algo" and r["slug"] == slug]
        prev_box = int(previous[-1]["box"]) if previous else None
        box = next_box(prev_box, hints, args.assisted, args.confidence)
        row = {"date": day.isoformat(), "track": track, "id": info["id"], "slug": slug,
               "title": info["title"], "difficulty": info["difficulty"],
               "pattern": info["pattern"] or "other", "kind": "review" if previous else "new",
               "minutes": str(args.minutes), "hints": str(hints),
               "assisted": "1" if args.assisted else "0", "confidence": str(args.confidence),
               "box": str(box), "next_review": (day + dt.timedelta(days=LADDER[box])).isoformat(),
               "note": args.note or ""}
        touched.append(update_approach(root, cfg, row))
    else:
        row = {"date": day.isoformat(), "track": track, "id": "", "slug": slug,
               "title": args.title or slug.replace("-", " ").capitalize(), "difficulty": "",
               "pattern": args.pattern or "", "kind": track, "minutes": str(args.minutes),
               "hints": str(hints), "assisted": "1" if args.assisted else "0",
               "confidence": str(args.confidence), "box": "", "next_review": "",
               "note": args.note or ""}
        touched.append(create_debrief(root, row))

    append_log(root, row)
    write_readme_stats(root, cfg)
    touched += [root / "log.csv", root / "README.md"]
    if args.edit and track != "algo":
        open_editor(root, touched[0])

    if track == "algo":
        print(f"logged {row['id']}. {row['title']} ({row['kind']}); "
              f"next re-solve {row['next_review']} (box {row['box']})")
        if row["pattern"] == "other":
            print("tip: pass -p PATTERN so it counts toward a pattern; keys:", ", ".join(PATTERNS))
        subject = (f"log: {row['id']}. {row['title']} · {PATTERNS.get(row['pattern'], row['pattern'])}"
                   f" · {row['minutes']}m · {plural(hints, 'hint')}"
                   f"{' + saw solution' if args.assisted else ''} · conf {row['confidence']}/5")
        body = f"Next re-solve: {row['next_review']}"
        if gaps:  # only reachable with --skip-gate
            body += "\nExplain-back skipped: " + "; ".join(gaps)
    else:
        print(f"logged {TRACK_NAMES[track]} session '{row['title']}' -> {touched[0].relative_to(root)}")
        subject = f"log: {TRACK_NAMES[track].lower()} session · {row['title']} · {row['minutes']}m"
        body = f"Debrief: {touched[0].relative_to(root).as_posix()}"
    if args.no_commit:
        return
    message = subject + "\n\n" + body
    if args.trailer:
        message += "\n\n" + "\n".join(args.trailer)
    push = cfg.get("auto_push", True) and not args.no_push
    git_commit(root, touched, message, push)


def cmd_start(args, root: Path, cfg: dict) -> None:
    """Write the plan before the code: approach, complexity and test cases, committed first."""
    slug = parse_slug(args.problem)
    if not slug:
        raise LcError("give a problem slug or URL")
    if not args.no_pull:
        git_pull(root)
    info = resolve_problem(root, cfg, slug, args)
    if not info["id"]:
        raise LcError(f"couldn't find the LeetCode number for '{slug}'. "
                      "Pass --id N (the number before the title on LeetCode).")
    notes = {"id": info["id"], "slug": slug, "title": info["title"],
             "difficulty": info["difficulty"], "pattern": info["pattern"] or "other"}
    path = approach_file(root, cfg, info["id"], slug)
    created = not path.exists()
    ensure_approach(root, cfg, notes)
    if args.edit:
        open_editor(root, path)
    rel = path.relative_to(root).as_posix()
    text = read_text(path)
    count = len(case_lines(text))
    has_plan = bool(his_words(note_sections(text).get("approach", "")))
    print(f"{'created' if created else 'using'} {rel}")
    if not has_plan and not count:
        print(f"Before you code, write your approach, its complexity and at least {MIN_CASES} test "
              f"cases there.\nThen run python lc.py start {slug} again to commit the plan "
              "(or add -e to open the file now).")
        return
    print(f"plan: {'approach' if has_plan else 'no approach yet'}, {plural(count, 'test case')}")
    if count < MIN_CASES:
        print(f"tip: {MIN_CASES} or more cases, picked to catch a wrong solution, not just the examples")
    if args.no_commit:
        return
    if not git_dirty(root, path):
        print("plan already committed")
        return
    message = (f"plan: {info['id']}. {info['title']} · {plural(count, 'test case')} before coding"
               "\n\nWritten before the first submit: the approach, its complexity and the test cases.")
    if args.trailer:
        message += "\n\n" + "\n".join(args.trailer)
    git_commit(root, [path], message, cfg.get("auto_push", True) and not args.no_push)


def cmd_verify(args, root: Path, cfg: dict) -> None:
    """His test cases against small changes to his accepted code (Python solutions)."""
    slug = parse_slug(args.problem)
    if not args.no_pull:
        git_pull(root)
    found = problem_dirs(root, cfg).get(slug)
    if not found:
        raise LcError(f"no solutions/<id>-{slug}/ folder yet. Run python lc.py start {slug} "
                      "before coding; LeetSync adds the code after the accept.")
    pid, folder = found
    code = solution_files(folder)
    python = [p for p in code if p.suffix == ".py"]
    if not python:
        if code:
            raise LcError(f"verify runs Python solutions so far, and this one is {code[0].name}. "
                          "Paste your cases into LeetCode's Testcase panel instead.")
        raise LcError(f"no accepted code in {folder.relative_to(root).as_posix()}/ yet. LeetSync "
                      "pushes it a minute or so after the accept; pull again.")
    notes = folder / "approach.md"
    lines = case_lines(read_text(notes)) if notes.exists() else []
    if not lines:
        raise LcError(f"no test cases yet. Add them to the ```cases block in "
                      f"{notes.relative_to(root).as_posix()}, one per line: inputs -> expected")
    cases = [parse_case(line) for line in lines]
    title = resolve_problem(root, cfg, slug, args)["title"]
    print(f"{pid}. {title}: checking {plural(len(cases), 'test case')} against "
          f"{python[0].relative_to(root).as_posix()}...")
    report = verify_solution(read_text(python[0]), [inputs for inputs, _ in cases], args.method,
                             args.timeout)

    print(f"\nYour cases against your accepted code ({report['method']}):")
    diffs = 0
    for i, (line, (_, expected), (ok, value)) in enumerate(zip(lines, cases, report["results"]), 1):
        got = json.dumps(value) if ok else value
        if not ok:
            print(f"  {i}. ERROR  {line}\n            your code raises {value}")
            diffs += 1
        elif expected is NO_EXPECTED:
            print(f"  {i}. ran    {line}\n            returns {got} (no expected value written)")
        elif same_answer(value, expected):
            print(f"  {i}. ok     {line}")
        else:
            diffs += 1
            print(f"  {i}. DIFF   {line}\n            your code returns {got}. Which one is right?")
            if any_order(value, expected):
                print("            (same items in another order: fine if any order is accepted)")
    if diffs:
        print("  A DIFF means the expectation or the code is wrong for that input. Running the "
              "input on LeetCode shows the official answer.")

    total, caught = len(report["caught"]), sum(report["caught"])
    percent = round(100 * caught / total) if total else 100
    print(f"\nMutation check: {plural(total, 'small change')} to your code, one at a time; "
          f"your cases caught {caught} ({percent}%).")
    if report["skipped"]:
        print(f"({report['skipped']} more possible changes weren't tried.)")
    survivors = [desc for (_, desc), hit in zip(report["sites"], report["caught"]) if not hit]
    if survivors:
        which = "This one" if len(survivors) == 1 else f"These {len(survivors)}"
        print(f"{which} got through. For each, find an input where the changed code would answer "
              "differently and add it to your cases, or write in approach.md why the change can't "
              "matter:")
        for desc in survivors:
            print(f"  - {desc}")
    elif total:
        print("Every change was caught.")
    if args.record and total:
        today = local_today(cfg).isoformat()
        record_verification(notes, f"- {today} · lc.py verify: {plural(len(cases), 'test case')} "
                                   f"caught {caught} of {total} mutants ({percent}%)")
        print(f"\nrecorded in {notes.relative_to(root).as_posix()}; lc.py log commits it")


def cmd_today(args, root: Path, cfg: dict) -> None:
    today = local_today(cfg)
    rows = load_log(root)
    days = practice_days(rows)
    last = max(days) if days else None
    alive = last is not None and (today - last).days <= 1
    streak = run_ending_at(days, last) if alive else 0
    if today in days:
        status = "done for today"
    elif streak:
        status = "practice today to keep it going"
    else:
        status = "start one today"
    print(f"{today} · streak {streak} · {status}\n")

    due = due_reviews(rows, today)
    print("Re-solve from scratch (no peeking at your old code):")
    for r in due[:5]:
        print(f"  {r['id']}. {r['title']} ({r['difficulty']}, {PATTERNS.get(r['pattern'], r['pattern'])})"
              f"  due {r['next_review']}")
    if not due:
        print("  nothing due")
    if len(due) > 5:
        print(f"  ...and {len(due) - 5} more")

    logged = set(latest_algo(rows))
    unlogged = [(pid, slug) for slug, (pid, _) in leetsync_dirs(root, cfg).items()
                if slug not in logged]
    if unlogged:
        print("\nSynced by LeetSync but not logged yet:")
        for pid, slug in unlogged:
            print(f"  {pid}-{slug}  ->  python lc.py verify {slug}, then "
                  f"python lc.py log {slug} -m MIN -H HINTS -c CONF")

    started = [(pid, slug) for slug, (pid, folder) in problem_dirs(root, cfg).items()
               if slug not in logged and not is_synced(folder) and (folder / "approach.md").exists()]
    if started:
        print("\nStarted, not accepted yet:")
        for pid, slug in started:
            print(f"  {pid}-{slug}  (plan in approach.md; after the accept: python lc.py verify {slug})")

    print("\nNext on the roadmap:")
    busy = set(leetsync_dirs(root, cfg)) | {slug for _, slug in started}
    for p in next_problems(load_roadmap(root), rows, n=3, synced=busy):
        print(f"  {p['id']}. {p['title']} ({p['difficulty']}, {PATTERNS.get(p['pattern'], p['pattern'])})"
              f"  https://leetcode.com/problems/{p['slug']}/")

    week = [r for r in rows if (today - dt.date.fromisoformat(r["date"])).days < 7]
    if not any(r["track"] != "algo" for r in week):
        recent_track = {}
        for r in rows:
            if r["track"] != "algo":
                recent_track[r["track"]] = r["date"]
        pick = min(TRACK_NAMES, key=lambda t: recent_track.get(t, ""))
        print(f"\nNo practical session in the last 7 days. Next up: {TRACK_NAMES[pick].lower()}"
              f" ({TRACKS[pick]}).")


def cmd_next(args, root: Path, cfg: dict) -> None:
    if args.pattern and args.pattern not in PATTERNS:
        raise LcError("unknown pattern; keys: " + ", ".join(PATTERNS))
    todo = next_problems(load_roadmap(root), load_log(root), n=args.n, pattern=args.pattern,
                         synced=set(leetsync_dirs(root, cfg)))
    for p in todo:
        print(f"{p['id']}. {p['title']} ({p['difficulty']}, {PATTERNS[p['pattern']]})  "
              f"https://leetcode.com/problems/{p['slug']}/")
    if not todo:
        print("roadmap done for this selection")


def cmd_stats(args, root: Path, cfg: dict) -> None:
    changed = write_readme_stats(root, cfg)
    print(render_stats(root, cfg))
    print("\nREADME.md updated" if changed else "\nREADME.md already current")


def check_errors(root: Path, cfg: dict) -> list[str]:
    errors = []
    roadmap = load_roadmap(root)
    seen = set()
    for i, p in enumerate(roadmap, start=2):
        where = f"roadmap.csv line {i}"
        if list(p) != ROADMAP_FIELDS:
            errors.append(f"{where}: columns must be {ROADMAP_FIELDS}")
            break
        if p["slug"] in seen:
            errors.append(f"{where}: duplicate slug {p['slug']}")
        seen.add(p["slug"])
        if p["pattern"] not in PATTERNS:
            errors.append(f"{where}: unknown pattern {p['pattern']}")
        if p["difficulty"] not in DIFFICULTIES:
            errors.append(f"{where}: bad difficulty {p['difficulty']}")
        if not p["id"].isdigit() or not p["order"].isdigit():
            errors.append(f"{where}: id and order must be numbers")
    path = root / "log.csv"
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        if header != LOG_FIELDS:
            errors.append(f"log.csv: header must be {','.join(LOG_FIELDS)}")
            return errors
    for i, r in enumerate(load_log(root), start=2):
        where = f"log.csv line {i}"
        try:
            dt.date.fromisoformat(r["date"])
            if r["track"] not in TRACKS:
                raise ValueError(f"unknown track {r['track']}")
            if not 1 <= int(r["confidence"]) <= 5 or int(r["minutes"]) < 0 or int(r["hints"]) < 0:
                raise ValueError("confidence 1-5, minutes and hints >= 0")
            if r["assisted"] not in ("0", "1"):
                raise ValueError("assisted must be 0 or 1")
            if r["track"] == "algo":
                if not r["id"].isdigit():
                    raise ValueError("algo rows need a problem number")
                if not 0 <= int(r["box"]) < len(LADDER):
                    raise ValueError("box out of range")
                dt.date.fromisoformat(r["next_review"])
        except (ValueError, TypeError, KeyError) as exc:
            errors.append(f"{where}: {exc}")
    readme = root / "README.md"
    if readme.exists() and not errors:
        if stats_block(root, cfg) not in read_text(readme):
            errors.append("README.md stats are stale: run python lc.py stats")
    return errors


def cmd_check(args, root: Path, cfg: dict) -> None:
    errors = check_errors(root, cfg)
    for e in errors:
        print("error:", e)
    if errors:
        raise SystemExit(1)
    print(f"ok: {len(load_roadmap(root))} roadmap problems, {len(load_log(root))} log entries")


def cmd_doctor(args, root: Path, cfg: dict) -> None:
    print(f"python {sys.version.split()[0]}")
    name = git(root, "config", "user.name", check=False).stdout.strip()
    email = git(root, "config", "user.email", check=False).stdout.strip()
    print(f"git identity: {name or '(none)'} <{email or 'none'}>")
    if not email:
        print("  set one: git config user.email YOUR_ID+USERNAME@users.noreply.github.com")
    elif not email.endswith("users.noreply.github.com"):
        print("  this email must be added to your GitHub account, or commits won't count "
              "on your contribution graph")
    remote = git(root, "remote", "get-url", "origin", check=False).stdout.strip()
    print(f"remote: {remote or '(none)'}")
    print(f"today: {local_today(cfg)} ({cfg.get('timezone') or 'machine clock'})")
    print(f"leetcode_username: {cfg.get('leetcode_username') or '(not set: stats card hidden)'}")
    print(f"LeetSync folders in {cfg['solutions_dir']}/: {len(leetsync_dirs(root, cfg))}")
    errors = check_errors(root, cfg)
    print("data files: " + ("ok" if not errors else f"{len(errors)} problem(s), run python lc.py check"))
    if not args.online:
        return
    roadmap = load_roadmap(root)
    print(f"checking {len(roadmap)} roadmap problems against LeetCode...")
    bad = 0
    for p in roadmap:
        remote = fetch_leetcode(p["slug"])
        if remote is None:
            print(f"  {p['slug']}: not found (or LeetCode unreachable)")
            bad += 1
            continue
        diffs = [f"{k} {p[k]!r} -> {remote[k]!r}" for k in ("id", "title", "difficulty")
                 if p[k] != remote[k]]
        if diffs:
            print(f"  {p['slug']}: " + "; ".join(diffs))
            bad += 1
    print("roadmap matches LeetCode" if not bad else f"{bad} roadmap row(s) need fixing")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lc", description="Daily interview-practice log.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("today", help="what to do today")

    p = sub.add_parser("next", help="next unsolved roadmap problems")
    p.add_argument("-n", type=int, default=5)
    p.add_argument("-p", "--pattern", help="only this pattern key")

    p = sub.add_parser("log", help="record an attempt or practice session")
    p.add_argument("problem", help="LeetCode slug or URL; for other tracks, a short session name")
    p.add_argument("-m", "--minutes", type=int, required=True, help="time spent")
    p.add_argument("-H", "--hints", type=int, help="hint rungs used (required for algo)")
    p.add_argument("-c", "--confidence", type=int, required=True,
                   help="1 = lost, 3 = got there, 5 = could teach it")
    p.add_argument("-p", "--pattern", help="pattern key (roadmap problems fill this in)")
    p.add_argument("-n", "--note", help="the key insight, one line, in your own words")
    p.add_argument("-a", "--assisted", action="store_true",
                   help="you saw a solution (resets the review schedule)")
    p.add_argument("-t", "--track", choices=list(TRACKS), default="algo")
    p.add_argument("--title", help="override the title")
    p.add_argument("--id", help="LeetCode problem number, if it can't be found")
    p.add_argument("--difficulty", choices=DIFFICULTIES)
    p.add_argument("--date", help="YYYY-MM-DD, if logging an earlier day's practice")
    p.add_argument("-e", "--edit", action="store_true",
                   help="open the notes file in your editor before committing")
    p.add_argument("--skip-gate", action="store_true",
                   help="log even though approach.md isn't finished (the commit says so)")
    p.add_argument("--trailer", action="append", help="extra line for the commit message")
    p.add_argument("--no-commit", action="store_true")
    p.add_argument("--no-push", action="store_true")
    p.add_argument("--no-pull", action="store_true")

    p = sub.add_parser("start", help="approach, complexity and test cases, committed before coding")
    p.add_argument("problem", help="LeetCode slug or URL")
    p.add_argument("-e", "--edit", action="store_true", help="open approach.md in your editor")
    p.add_argument("-p", "--pattern", help="pattern key (roadmap problems fill this in)")
    p.add_argument("--id", help="LeetCode problem number, if it can't be found")
    p.add_argument("--title", help="override the title")
    p.add_argument("--difficulty", choices=DIFFICULTIES)
    p.add_argument("--trailer", action="append", help="extra line for the commit message")
    p.add_argument("--no-commit", action="store_true")
    p.add_argument("--no-push", action="store_true")
    p.add_argument("--no-pull", action="store_true")

    p = sub.add_parser("verify", help="run your test cases against small changes to your code")
    p.add_argument("problem", help="LeetCode slug or URL")
    p.add_argument("--method", help="the Solution method to call, if it picks the wrong one")
    p.add_argument("--timeout", type=float, help="seconds per changed copy (default: scaled)")
    p.add_argument("--record", action="store_true", help="add the result to approach.md")
    p.add_argument("--no-pull", action="store_true")

    sub.add_parser("stats", help="rebuild the README stats block")
    sub.add_parser("check", help="validate data files and README (CI)")
    p = sub.add_parser("doctor", help="check setup")
    p.add_argument("--online", action="store_true", help="verify roadmap.csv against LeetCode")
    return parser


COMMANDS = {"today": cmd_today, "next": cmd_next, "start": cmd_start, "verify": cmd_verify,
            "log": cmd_log, "stats": cmd_stats, "check": cmd_check, "doctor": cmd_doctor}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = build_parser().parse_args(argv)
    try:
        COMMANDS[args.command](args, root, load_config(root))
    except LcError as exc:
        print("error:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
