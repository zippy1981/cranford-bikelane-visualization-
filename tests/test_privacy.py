"""The repository is public. Nothing private may be tracked, read by the app or built into the data."""

import subprocess

import pytest

from pipeline.config import ROOT


def tracked() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return out.stdout.splitlines()


def ignored(path: str) -> bool:
    return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


def test_no_private_file_is_tracked():
    files = tracked()
    assert [f for f in files if f.startswith("inputs/")] in ([], ["inputs/README.md"])
    assert not [
        f for f in files if f.startswith(("data/feedback/", "data/raw/")) and not f.endswith("README.md")
    ]


@pytest.mark.parametrize(
    "path", ["inputs/survey_responses_cleaned.csv", "inputs/a/b.csv", "data/feedback/feedback.sqlite3"]
)
def test_private_paths_are_ignored(path):
    tracked()
    assert ignored(path)


def test_only_the_stripping_script_reads_the_private_survey():
    readers = {
        str(p.relative_to(ROOT))
        for folder in ("app", "pipeline", "scripts")
        for p in (ROOT / folder).rglob("*.py")
        if "SURVEY_PRIVATE" in p.read_text() or "survey_responses_cleaned" in p.read_text()
    }
    assert readers == {"pipeline/config.py", "scripts/make_public_survey.py"}
