import datetime as dt
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["LC_OFFLINE"] = "1"  # tests never call LeetCode
import lc  # noqa: E402

# What LeetSync writes as solutions/<id>-<slug>/README.md (statement shortened).
LEETSYNC_README = (
    '<h2><a href="https://leetcode.com/problems/add-two-numbers">Add Two Numbers</a></h2> '
    "<img src='https://img.shields.io/badge/Difficulty-Medium-orange' alt='Difficulty: Medium' />"
    "<hr><p>You are given two non-empty linked lists...</p>")


class Repo:
    """A throwaway copy of the repo's data files."""

    def __init__(self, test: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("roadmap.csv", "log.csv", "lc.config.json", "README.md"):
            shutil.copy(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "templates", self.root / "templates")
        (self.root / "solutions").mkdir()

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lc.main(list(argv), root=self.root)
        return code, out.getvalue() + err.getvalue()

    def log(self, *argv):
        """Log for scheduling tests; GateTest covers the explain-back gate itself."""
        return self.run("log", *argv, "--no-commit", "--no-pull", "--skip-gate")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def rows(self):
        return lc.load_log(self.root)

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")


class ScheduleTest(unittest.TestCase):
    def test_first_solve(self):
        self.assertEqual(lc.next_box(None, hints=0, assisted=False, confidence=4), 3)
        self.assertEqual(lc.next_box(None, hints=0, assisted=False, confidence=3), 2)
        self.assertEqual(lc.next_box(None, hints=1, assisted=False, confidence=5), 1)
        self.assertEqual(lc.next_box(None, hints=0, assisted=False, confidence=2), 1)
        self.assertEqual(lc.next_box(None, hints=3, assisted=True, confidence=4), 0)

    def test_review(self):
        self.assertEqual(lc.next_box(3, hints=0, assisted=False, confidence=5), 4)
        self.assertEqual(lc.next_box(3, hints=0, assisted=False, confidence=3), 3)
        self.assertEqual(lc.next_box(3, hints=1, assisted=False, confidence=4), 2)
        self.assertEqual(lc.next_box(0, hints=1, assisted=False, confidence=4), 0)
        self.assertEqual(lc.next_box(5, hints=0, assisted=True, confidence=5), 0)
        self.assertEqual(lc.next_box(6, hints=0, assisted=False, confidence=5), 6)


class StreakTest(unittest.TestCase):
    def test_runs(self):
        d = dt.date(2026, 11, 1)
        days = {d, d + dt.timedelta(1), d + dt.timedelta(2), d + dt.timedelta(4)}
        self.assertEqual(lc.run_ending_at(days, d + dt.timedelta(2)), 3)
        self.assertEqual(lc.run_ending_at(days, d + dt.timedelta(4)), 1)
        self.assertEqual(lc.run_ending_at(days, d + dt.timedelta(3)), 0)
        self.assertEqual(lc.longest_run(days), 3)
        self.assertEqual(lc.longest_run(set()), 0)


class ParseSlugTest(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(lc.parse_slug("https://leetcode.com/problems/two-sum/description/"), "two-sum")
        self.assertEqual(lc.parse_slug("1-two-sum"), "two-sum")
        self.assertEqual(lc.parse_slug("Two Sum"), "two-sum")
        self.assertEqual(lc.parse_slug("3sum"), "3sum")


class LogAlgoTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)

    def test_first_solve_then_review(self):
        code, out = self.repo.log("two-sum", "-m", "18", "-H", "0", "-c", "4",
                                  "-n", "store complement -> index", "--date", "2026-11-16")
        self.assertEqual(code, 0, out)
        row = self.repo.rows()[-1]
        self.assertEqual((row["id"], row["kind"], row["box"], row["next_review"]),
                         ("1", "new", "3", "2026-11-30"))
        self.assertEqual(row["pattern"], "hashing")
        notes = self.repo.read("solutions/1-two-sum/approach.md")
        self.assertIn("# 1. Two Sum", notes)
        self.assertIn("store complement -> index", notes)
        self.assertIn("| 2026-11-16 | new | 18 | 0 | 4/5 | 2026-11-30 |", notes)
        readme = self.repo.read("README.md")
        self.assertIn("**Streak:** 1 day as of 2026-11-16", readme)
        self.assertIn("**Problems logged:** 1 (1 Easy", readme)

        code, out = self.repo.log("two-sum", "-m", "9", "-H", "1", "-c", "3", "--date", "2026-11-30")
        self.assertEqual(code, 0, out)
        row = self.repo.rows()[-1]
        self.assertEqual((row["kind"], row["box"], row["next_review"]), ("review", "2", "2026-12-07"))
        notes = self.repo.read("solutions/1-two-sum/approach.md")
        first = notes.index("| 2026-11-16 |")
        second = notes.index("| 2026-11-30 | review | 9 | 1 | 3/5 | 2026-12-07 |")
        self.assertLess(first, second)
        self.assertEqual(lc.check_errors(self.repo.root, lc.load_config(self.repo.root)), [])

    def test_assisted_is_visible(self):
        self.repo.log("valid-anagram", "-m", "30", "-H", "3", "-c", "2", "-a", "--date", "2026-11-16")
        row = self.repo.rows()[-1]
        self.assertEqual((row["assisted"], row["box"], row["next_review"]), ("1", "0", "2026-11-17"))
        readme = self.repo.read("README.md")
        self.assertIn("3 + saw solution", readme)
        self.assertIn("**Solved first try without hints:** 0%", readme)

    def test_hints_required_for_algo(self):
        code, out = self.repo.log("two-sum", "-m", "10", "-c", "4")
        self.assertEqual(code, 1)
        self.assertIn("--hints is required", out)

    def test_leetsync_folder_supplies_metadata(self):
        folder = self.repo.root / "solutions" / "2-add-two-numbers"
        folder.mkdir()
        (folder / "README.md").write_text(LEETSYNC_README, encoding="utf-8")
        lc.local_today, saved = (lambda cfg: dt.date(2026, 11, 16)), lc.local_today
        try:
            _, out = self.repo.run("today")
        finally:
            lc.local_today = saved
        self.assertIn("2-add-two-numbers", out)  # synced but not logged yet
        folder2 = self.repo.root / "solutions" / "217-contains-duplicate"
        folder2.mkdir()
        (folder2 / "contains-duplicate.py").write_text("# accepted code\n", encoding="utf-8")
        _, out = self.repo.run("next", "-n", "1")
        self.assertNotIn("Contains Duplicate", out)  # synced counts as solved
        code, out = self.repo.log("add-two-numbers", "-m", "30", "-H", "2", "-c", "2",
                                  "-p", "linked-list", "--date", "2026-11-16")
        self.assertEqual(code, 0, out)
        row = self.repo.rows()[-1]
        self.assertEqual((row["id"], row["title"], row["difficulty"], row["box"]),
                         ("2", "Add Two Numbers", "Medium", "1"))
        self.assertTrue((folder / "approach.md").exists())
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["README.md", "approach.md"])

    def test_unknown_problem_needs_id(self):
        code, out = self.repo.log("some-new-problem", "-m", "20", "-H", "0", "-c", "3")
        self.assertEqual(code, 1)
        self.assertIn("--id", out)
        code, out = self.repo.log("some-new-problem", "-m", "20", "-H", "0", "-c", "3",
                                  "--id", "3999", "--difficulty", "Hard", "--date", "2026-11-16")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.repo.rows()[-1]["pattern"], "other")
        self.assertIn("| other | 1 solved (off roadmap) |", self.repo.read("README.md"))

    def test_attempt_rows_stay_in_the_table(self):
        self.repo.log("two-sum", "-m", "18", "-H", "0", "-c", "4", "--date", "2026-11-16")
        path = self.repo.root / "solutions/1-two-sum/approach.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n## Later thoughts\nhash maps\n",
                        encoding="utf-8")
        self.repo.log("two-sum", "-m", "8", "-H", "0", "-c", "5", "--date", "2026-11-30")
        lines = path.read_text(encoding="utf-8").splitlines()
        i = lines.index("| 2026-11-16 | new | 18 | 0 | 4/5 | 2026-11-30 |")
        self.assertTrue(lines[i + 1].startswith("| 2026-11-30 | review | 8 |"))
        self.assertIn("## Later thoughts", lines)


class PracticalTest(unittest.TestCase):
    def test_design_session(self):
        repo = Repo(self)
        code, out = repo.log("rate-limiter", "-t", "design", "-m", "60", "-c", "3",
                             "-n", "settle the API first", "--date", "2026-11-17")
        self.assertEqual(code, 0, out)
        debrief = repo.read("practical/2026-11-17-design-rate-limiter/debrief.md")
        self.assertIn("Code design: Rate limiter", debrief)
        self.assertIn("settle the API first", debrief)
        row = repo.rows()[-1]
        self.assertEqual((row["box"], row["next_review"]), ("", ""))
        readme = repo.read("README.md")
        self.assertIn("Code design 1", readme)
        self.assertIn("(practical/2026-11-17-design-rate-limiter/debrief.md)", readme)


class TodayTest(unittest.TestCase):
    def test_due_and_next(self):
        repo = Repo(self)
        repo.log("two-sum", "-m", "25", "-H", "2", "-c", "2", "-a", "--date", "2026-11-16")
        lc.local_today, saved = (lambda cfg: dt.date(2026, 11, 18)), lc.local_today
        try:
            code, out = repo.run("today")
        finally:
            lc.local_today = saved
        self.assertEqual(code, 0, out)
        self.assertIn("streak 0", out)
        self.assertIn("1. Two Sum (Easy, Arrays & Hashing)  due 2026-11-17", out)
        self.assertIn("217. Contains Duplicate", out)  # first unsolved roadmap problem
        self.assertIn("No practical session in the last 7 days", out)


class CheckTest(unittest.TestCase):
    def test_real_repo_is_consistent(self):
        self.assertEqual(lc.check_errors(ROOT, lc.load_config(ROOT)), [])

    def test_bad_row_fails(self):
        repo = Repo(self)
        with open(repo.root / "log.csv", "a", encoding="utf-8") as f:
            f.write("2026-11-16,algo,1,two-sum,Two Sum,Easy,hashing,new,10,0,0,9,3,2026-11-30,\n")
        errors = lc.check_errors(repo.root, lc.load_config(repo.root))
        self.assertTrue(any("confidence" in e for e in errors), errors)

    def test_stale_readme_fails(self):
        repo = Repo(self)
        repo.log("two-sum", "-m", "18", "-H", "0", "-c", "4", "--date", "2026-11-16")
        readme = repo.root / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8").replace("1 day", "9 days"),
                          encoding="utf-8")
        errors = lc.check_errors(repo.root, lc.load_config(repo.root))
        self.assertTrue(any("stale" in e for e in errors), errors)

    def test_markdown_escaping(self):
        self.assertEqual(lc.md("All O`one | x"), "All O\\`one \\| x")


@unittest.skipUnless(shutil.which("git"), "git not installed")
class CommitTest(unittest.TestCase):
    def test_commit_message_and_files(self):
        repo = Repo(self)
        root = repo.root

        def git(*args):
            return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                                  text=True).stdout

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.com")
        git("config", "commit.gpgsign", "false")
        git("add", ".")
        git("commit", "-qm", "init")
        (root / "scratch.txt").write_text("not mine to commit", encoding="utf-8")
        repo.write("solutions/1-two-sum/approach.md", notes())  # passes the explain-back gate
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lc.main(["log", "two-sum", "-m", "18", "-H", "0", "-c", "4", "--no-push",
                            "--date", "2026-11-16", "--trailer", "Co-Authored-By: Someone <a@b.c>"],
                           root=root)
        self.assertEqual(code, 0, err.getvalue())
        message = git("log", "-1", "--format=%B")
        self.assertTrue(message.startswith("log: 1. Two Sum · Arrays & Hashing · 18m · 0 hints · conf 4/5"))
        self.assertIn("Next re-solve: 2026-11-30", message)
        self.assertIn("Co-Authored-By: Someone <a@b.c>", message)
        files = git("show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(sorted(files), ["README.md", "log.csv", "solutions/1-two-sum/approach.md"])
        self.assertIn("scratch.txt", git("status", "--porcelain"))  # left alone
        self.assertNotIn("Explain-back skipped", message)

        # A plan is committed on its own, before any code exists.
        code, out = repo.run("start", "some-new-problem", "--id", "3999", "--difficulty", "Hard",
                             "--no-push", "--no-pull")
        self.assertEqual(code, 0, out)
        self.assertIn("Before you code", out)  # template only: nothing to commit yet
        repo.write("solutions/3999-some-new-problem/approach.md", notes())
        code, out = repo.run("start", "some-new-problem", "--no-push", "--no-pull")
        self.assertEqual(code, 0, out)
        message = git("log", "-1", "--format=%B")
        self.assertTrue(message.startswith("plan: 3999. Some New Problem · 3 test cases before coding"),
                        message)
        files = git("show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(files, ["solutions/3999-some-new-problem/approach.md"])
        _, out = repo.run("start", "some-new-problem", "--no-push", "--no-pull")
        self.assertIn("plan already committed", out)

    def test_skipped_gate_is_in_the_commit(self):
        repo = Repo(self)

        def git(*args):
            return subprocess.run(["git", *args], cwd=repo.root, check=True, capture_output=True,
                                  text=True).stdout

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.com")
        git("config", "commit.gpgsign", "false")
        git("add", ".")
        git("commit", "-qm", "init")
        code, out = repo.run("log", "two-sum", "-m", "18", "-H", "0", "-c", "4", "--no-push",
                             "--no-pull", "--skip-gate", "--date", "2026-11-16")
        self.assertEqual(code, 0, out)
        message = git("log", "-1", "--format=%B")
        self.assertIn("Explain-back skipped: no notes yet (approach.md)", message)
        repo.run("start", "valid-anagram", "--no-commit", "--no-pull")
        code, out = repo.run("log", "valid-anagram", "-m", "20", "-H", "1", "-c", "3", "--no-push",
                             "--no-pull", "--skip-gate", "--date", "2026-11-17")
        self.assertEqual(code, 0, out)
        message = git("log", "-1", "--format=%B")
        self.assertIn("Explain-back skipped: key insight", message)
        self.assertIn("test cases: 0 of 3", message)


def notes(cases=("[1, 2] -> 3", "[0, 0] -> 0", "[-1, 1] -> 0"), insight="Insight in my words.",
          approach="Steps in my words.", time="O(n)", space="O(1)"):
    """A filled-in approach.md (fixture text, not a real solution)."""
    return ("# 3999. Some New Problem\n\n"
            f"## Key insight\n{insight}\n\n"
            f"## Approach\n{approach}\n\n"
            f"## Complexity\n- Time: {time}\n- Space: {space}\n\n"
            "## My test cases\n<!-- comment -->\n```cases\n" + "\n".join(cases) + "\n```\n\n"
            "## Mistakes and edge cases\n\n"
            "## Attempts\n| Date | Kind | Minutes | Hints | Confidence | Next re-solve |\n"
            "|---|---|---|---|---|---|\n")


class GateTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)

    def log(self, *argv):
        return self.repo.run("log", *argv, "--no-commit", "--no-pull")

    def test_no_notes_no_log(self):
        before = self.repo.read("README.md")
        code, out = self.log("two-sum", "-m", "18", "-H", "0", "-c", "4")
        self.assertEqual(code, 1)
        self.assertIn("explain-back first", out)
        self.assertIn("python lc.py start two-sum -e", out)
        self.assertEqual(self.repo.rows(), [])
        self.assertEqual(self.repo.read("README.md"), before)

    def test_template_lists_every_gap(self):
        self.repo.run("start", "two-sum", "--no-commit", "--no-pull")
        code, out = self.log("two-sum", "-m", "18", "-H", "0", "-c", "4")
        self.assertEqual(code, 1)
        for gap in ("key insight", "approach:", "complexity: time", "complexity: space",
                    "test cases: 0 of 3"):
            self.assertIn(gap, out)
        self.assertEqual(self.repo.rows(), [])

    def test_filled_notes_pass_and_keep_the_cases(self):
        self.repo.write("solutions/1-two-sum/approach.md", notes())
        code, out = self.log("two-sum", "-m", "18", "-H", "0", "-c", "4", "--date", "2026-11-16")
        self.assertEqual(code, 0, out)
        text = self.repo.read("solutions/1-two-sum/approach.md")
        self.assertIn("[-1, 1] -> 0", text)
        self.assertIn("| 2026-11-16 | new | 18 | 0 | 4/5 | 2026-11-30 |", text)

    def test_coach_notes_and_comments_dont_count(self):
        text = notes(insight="Coach note: the insight is mine, not his.",
                     approach="<!-- just a comment -->", time="", cases=("[1] -> 1", "# [2] -> 2"))
        self.repo.write("solutions/1-two-sum/approach.md", text)
        code, out = self.log("two-sum", "-m", "18", "-H", "0", "-c", "4")
        self.assertEqual(code, 1)
        for gap in ("key insight", "approach:", "complexity: time", "test cases: 1 of 3"):
            self.assertIn(gap, out)
        self.assertNotIn("complexity: space", out)

    def test_note_fills_the_insight(self):
        self.repo.run("start", "two-sum", "--no-commit", "--no-pull")
        path = self.repo.root / "solutions/1-two-sum/approach.md"
        text = path.read_text(encoding="utf-8")
        text = text.replace("## Approach\n", "## Approach\nSteps in my words.\n")
        text = text.replace("- Time:", "- Time: O(n)").replace("- Space:", "- Space: O(n)")
        text = text.replace("```cases\n", "```cases\n[1] -> 1\n[2] -> 2\n[3] -> 3\n")
        path.write_text(text, encoding="utf-8")
        code, out = self.log("two-sum", "-m", "18", "-H", "0", "-c", "4", "-n", "my one-line insight")
        self.assertEqual(code, 0, out)
        self.assertIn("## Key insight\nmy one-line insight\n", path.read_text(encoding="utf-8"))

    def test_practical_sessions_have_no_gate(self):
        code, out = self.log("rate-limiter", "-t", "design", "-m", "60", "-c", "3")
        self.assertEqual(code, 0, out)


class StartTest(unittest.TestCase):
    def test_plan_folder_is_not_a_solve(self):
        repo = Repo(self)
        code, out = repo.run("start", "contains-duplicate", "--no-commit", "--no-pull")
        self.assertEqual(code, 0, out)
        text = repo.read("solutions/217-contains-duplicate/approach.md")
        self.assertIn("# 217. Contains Duplicate", text)
        self.assertIn("## My test cases", text)
        self.assertIn("```cases\n```", text)
        self.assertIn("python lc.py verify contains-duplicate", text)
        lc.local_today, saved = (lambda cfg: dt.date(2026, 12, 1)), lc.local_today
        try:
            _, out = repo.run("today")
        finally:
            lc.local_today = saved
        self.assertIn("Started, not accepted yet:\n  217-contains-duplicate", out)
        self.assertNotIn("Synced by LeetSync", out)
        self.assertIn("Next on the roadmap:\n  242. Valid Anagram", out)
        _, out = repo.run("next", "-n", "1")
        self.assertIn("217. Contains Duplicate", out)  # still unsolved


class ParseCaseTest(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(lc.parse_case("[2,7,11,15], 9 -> [0,1]"), ([[2, 7, 11, 15], 9], [0, 1]))
        self.assertEqual(lc.parse_case('"anagram", "nagaram" -> true'), (["anagram", "nagaram"], True))
        self.assertEqual(lc.parse_case("[1,null,2]->[1,2]"), ([[1, None, 2]], [1, 2]))
        args, expected = lc.parse_case("[[1,1],[1,0]], 0, 0")
        self.assertEqual(args, [[[1, 1], [1, 0]], 0, 0])
        self.assertIs(expected, lc.NO_EXPECTED)
        # copied from a LeetCode example, argument names and all
        self.assertEqual(lc.parse_case('grid = [[1,0]], r = 0, word = "a=b" -> 2'),
                         ([[[1, 0]], 0, "a=b"], 2))
        text = "```cases\n  [1] -> 1\n  ```\n"  # an indented fence still counts
        self.assertEqual(lc.case_lines(text), ["[1] -> 1"])

    def test_bad_input_says_why(self):
        with self.assertRaises(lc.LcError) as ctx:
            lc.parse_case("['a', 'b'] -> true")
        self.assertIn("the way LeetCode does", str(ctx.exception))

    def test_case_lines_skip_comments_and_blanks(self):
        text = "## My test cases\n<!-- ```cases\nnot this\n``` -->\n```cases\n[1] -> 1\n\n# not me\n[2]\n```\n"
        self.assertEqual(lc.case_lines(text), ["[1] -> 1", "[2]"])


# Toy problems for the verify tests: deliberately not LeetCode problems on the roadmap.
COUNT_ABOVE = '''class Solution:
    def countAbove(self, nums: List[int], k: int) -> int:
        """How many values are bigger than k."""
        count = 0
        for x in nums:
            if x > k:
                count += 1
        print("debug output must not break verify")
        return count
'''
DIGIT_SUM = '''class Solution:
    def digitSum(self, n: int) -> int:
        total = 0
        while n > 0:
            total += n % 10
            n //= 10
        return total
'''
SHAPES = '''class Solution:
    def sumList(self, head: Optional[ListNode]) -> int:
        total = 0
        while head:
            total += head.val
            head = head.next
        return total

    def treeValues(self, root: Optional[TreeNode]) -> List[int]:
        return [] if not root else self.treeValues(root.left) + [root.val] + self.treeValues(root.right)

    def clipNegatives(self, nums: List[int]) -> None:
        for i, x in enumerate(nums):
            nums[i] = max(x, 0)

    def countdown(self, n: int) -> Optional[ListNode]:
        head = None
        for i in range(1, n + 1):
            head = ListNode(i, head)
        return head
'''


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)
        folder = "solutions/9001-count-above/"
        self.repo.write(folder + "README.md",
                        '<h2><a href="https://leetcode.com/problems/count-above">Count Above</a></h2> '
                        "<img alt='Difficulty: Easy' />")
        self.repo.write(folder + "count-above.py", COUNT_ABOVE)

    def verify(self, *cases, record=False):
        self.repo.write("solutions/9001-count-above/approach.md", notes(cases=cases))
        extra = ["--record"] if record else []
        return self.repo.run("verify", "count-above", "--no-pull", *extra)

    def test_weak_cases_let_a_change_through(self):
        code, out = self.verify("[1,5,9], 4 -> 2", "[], 4 -> 0", "[7], 0 -> 1")
        self.assertEqual(code, 0, out)
        self.assertIn("1. ok     [1,5,9], 4 -> 2", out)
        self.assertIn("got through", out)
        self.assertIn("line 6: `x > k` -> `x >= k`", out)  # nothing equal to k in these cases

    def test_good_cases_catch_everything(self):
        code, out = self.verify("[1,5,9], 4 -> 2", "[4], 4 -> 0", "[7], 0 -> 1")
        self.assertEqual(code, 0, out)
        self.assertIn("Every change was caught.", out)
        self.assertIn("(100%)", out)

    def test_wrong_expectation_is_flagged(self):
        code, out = self.verify("[1,5,9], 4 -> 3", "[5,6], 4 -> [2]", "[4], 4")
        self.assertEqual(code, 0, out)
        self.assertIn("1. DIFF   [1,5,9], 4 -> 3\n            your code returns 2", out)
        self.assertIn("3. ran    [4], 4\n            returns 0 (no expected value written)", out)

    def test_record_adds_a_verification_line(self):
        self.verify("[1,5,9], 4 -> 2", "[4], 4 -> 0", "[7], 0 -> 1", record=True)
        text = self.repo.read("solutions/9001-count-above/approach.md")
        self.assertRegex(text, r"## Verification\n- \d{4}-\d\d-\d\d · lc\.py verify: 3 test cases "
                               r"caught (\d+) of \1 mutants \(100%\)\n\n## Attempts")

    def test_other_languages_say_so(self):
        self.repo.write("solutions/9002-other/other.cpp", "// accepted code\n")
        self.repo.write("solutions/9002-other/approach.md", notes())
        code, out = self.repo.run("verify", "other", "--no-pull")
        self.assertEqual(code, 1)
        self.assertIn("verify runs Python solutions so far", out)

    def test_needs_cases(self):
        self.repo.run("start", "count-above", "--no-commit", "--no-pull")
        code, out = self.repo.run("verify", "count-above", "--no-pull")
        self.assertEqual(code, 1)
        self.assertIn("no test cases yet", out)

    def test_hangs_and_crashes_count_as_caught(self):
        report = lc.verify_solution(DIGIT_SUM, [[123], [0], [7]], timeout=0.5)
        self.assertGreaterEqual(len(report["caught"]), 8)
        self.assertTrue(all(report["caught"]), report["sites"])

    def test_lists_trees_and_in_place(self):
        run = lc.run_solution(SHAPES, "sumList", [[[1, 2, 3]], [[]]], timeout=10)
        self.assertEqual(run["results"], [[True, 6], [True, 0]])
        run = lc.run_solution(SHAPES, "treeValues", [[[2, 1, 3]], [[1, None, 2]]], timeout=10)
        self.assertEqual(run["results"], [[True, [1, 2, 3]], [True, [1, 2]]])
        run = lc.run_solution(SHAPES, "clipNegatives", [[[-1, 2, -3]]], timeout=10)
        self.assertEqual(run["results"], [[True, [0, 2, 0]]])  # "-> None": the list it changed
        run = lc.run_solution(SHAPES, "countdown", [[3]], timeout=10)
        self.assertEqual(run["results"], [[True, [3, 2, 1]]])
        run = lc.run_solution(SHAPES, "sumList", [[[1], 2]], timeout=10)
        self.assertFalse(run["results"][0][0])  # too many inputs: reported, not a crash
        self.assertEqual(lc.run_solution(SHAPES, None, [[[5]]], timeout=10)["method"], "sumList")


if __name__ == "__main__":
    unittest.main()
