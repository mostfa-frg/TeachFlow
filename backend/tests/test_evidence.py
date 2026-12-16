from app.evidence import suggest
from app.subtitles import cues


def test_passages_keep_exact_unicode_offsets_and_cue_times(monkeypatch):
    monkeypatch.setenv("TEACHFLOW_EMBEDDING_MODEL", "")
    monkeypatch.setenv("TEACHFLOW_RERANKER", "")
    source = "WEBVTT\r\n\r\n00:01.000 --> 00:04.000\r\n🎓 نَشرح أهمية الدوال\r\n\r\n00:05.000 --> 00:06.000\r\nLoops repeat a statement."
    hits = suggest(source, cues(source), {0: "اهمية الدوال", 1: "Loops", 2: "Taxonomy"})
    for index in [0, 1]:
        quote = hits[index][0]
        assert quote["start"] == cues(source)[index]["start"]
        assert source[quote["start"] : quote["end"]] == quote["snippet"]
    assert hits[2] == []


def test_match_near_end_of_long_notes(monkeypatch):
    monkeypatch.setenv("TEACHFLOW_EMBEDDING_MODEL", "")
    monkeypatch.setenv("TEACHFLOW_RERANKER", "")
    source = "An introduction. " * 3000 + "Gradient descent reduces loss."
    assert (
        suggest(source, [], {0: "gradient descent"})[0][0]["snippet"]
        == "Gradient descent reduces loss."
    )


def test_repeated_quotes_stay_distinct(monkeypatch):
    monkeypatch.setenv("TEACHFLOW_EMBEDDING_MODEL", "")
    monkeypatch.setenv("TEACHFLOW_RERANKER", "")
    source = "Functions return values. Functions return values."
    assert [q["start"] for q in suggest(source, [], {0: "functions"})[0]] == [0, 25]
