import importlib.util

import pytest

from pipeline.config import ROOT, load

spec = importlib.util.spec_from_file_location(
    "make_public_survey", ROOT / "scripts" / "make_public_survey.py"
)
mps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mps)

KEYS = [*load("survey_roads")["roads"], "wants_protected", "prefers_non_major"]


def test_counts_match_the_brief(private_survey):
    public, _ = mps.make_public(private_survey)
    roads = load("survey_roads")
    assert len(public) == roads["respondents"]
    assert {k: int(public[k].sum()) for k in roads["roads"]} == {
        k: r["requests"] for k, r in roads["roads"].items()
    }
    assert (public["wants_protected"].sum(), public["prefers_non_major"].sum()) == (18, 4)


def test_only_safe_columns_and_values_survive(private_survey, tmp_path):
    source, target = tmp_path / "in.csv", tmp_path / "out.csv"
    private_survey.to_csv(source, index=False)
    assert mps.main(["--input", str(source), "--output", str(target)]) == 0
    text = target.read_text()
    assert text.splitlines()[0].split(",") == KEYS
    assert set("".join(text.splitlines()[1:])) <= set("01,")


def test_a_column_marking_minors_is_never_used(private_survey):
    _, found = mps.make_public(private_survey)
    assert "Is a minor" not in found.values()
    with pytest.raises(mps.SurveyError, match="prefers_non_major"):
        mps.make_public(private_survey.drop(columns="Prefers non-major roads"))


def test_free_text_is_not_mistaken_for_a_road(private_survey):
    with pytest.raises(mps.SurveyError, match="springfield"):
        mps.make_public(private_survey.drop(columns="Springfield Ave"))
    with pytest.raises(mps.SurveyError, match="Not a yes/no column"):
        mps.make_public(private_survey, {"springfield": "Home street"})


def test_union_halves_are_told_apart(private_survey):
    _, found = mps.make_public(private_survey)
    assert found["n_union"] == "N Union Ave"
    assert found["s_union"] == "S Union Ave"
    assert found["union_unspecified"].startswith("Union Ave")


def test_two_candidates_stop_the_script_without_showing_values(private_survey, tmp_path, capsys):
    private_survey["Springfield Ave again"] = private_survey["Springfield Ave"]
    source, target = tmp_path / "in.csv", tmp_path / "out.csv"
    private_survey.to_csv(source, index=False)
    assert mps.main(["--input", str(source), "--output", str(target)]) == 1
    shown = capsys.readouterr().out
    assert "Springfield Ave again" in shown and "example.com" not in shown
    assert not target.exists()


def test_row_order_does_not_follow_the_input(private_survey):
    public, _ = mps.make_public(private_survey)
    again, _ = mps.make_public(private_survey.sample(frac=1, random_state=1))
    assert public.equals(again)
