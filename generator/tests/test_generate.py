import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import generate as g  # noqa: E402
from config import Config  # noqa: E402

NOW = datetime(2026, 1, 31, 12, 0, tzinfo=timezone.utc)
ARTICLE = {
    "title": "Titolo di prova", "summary": "Sommario", "body": "Corpo.",
    "sources": [{"title": "A", "url": "https://a.example/x"}],
    "published_at": "2026-01-31T08:00:00Z",
}


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def art(id_, url, generated_at=NOW, topic="ai"):
    return {"id": id_, "topic_id": topic, "title": id_, "summary": "s", "body": "b",
            "sources": [{"title": "t", "url": url}], "published_at": iso(generated_at),
            "generated_at": iso(generated_at)}


# ---- JSON extraction -------------------------------------------------------

def test_extract_plain():
    assert g.extract_json_array('[{"a": 1}]') == [{"a": 1}]


def test_extract_code_fence():
    assert g.extract_json_array('```json\n[{"a": 1}]\n```') == [{"a": 1}]


def test_extract_with_prose_around():
    text = 'Ecco gli articoli:\n[{"a": "x [y]"}]\nSpero ti piacciano [davvero].'
    assert g.extract_json_array(text) == [{"a": "x [y]"}]


def test_extract_empty_array_is_valid():
    assert g.extract_json_array("Nessuna notizia: []") == []


def test_extract_invalid_raises():
    with pytest.raises(g.InvalidOutputError):
        g.extract_json_array("niente json qui")


# ---- Validation / ids ------------------------------------------------------

def test_validate_drops_bad_items_and_bad_sources():
    raw = [
        ARTICLE,
        {"title": "no body", "summary": "s", "sources": [{"url": "https://x.y"}]},
        {**ARTICLE, "title": "no valid source", "sources": [{"title": "x", "url": "ftp://nope"}]},
        "garbage",
    ]
    out = g.validate_articles(raw, NOW, 3)
    assert [a["title"] for a in out] == ["Titolo di prova"]


def test_validate_bad_date_falls_back_to_now_and_caps_items():
    raw = [{**ARTICLE, "title": f"t{i}", "published_at": "boh"} for i in range(5)]
    out = g.validate_articles(raw, NOW, 3)
    assert len(out) == 3
    assert out[0]["published_at"] == iso(NOW)


def test_article_id_is_stable_and_normalized():
    a = g.make_article_id("ai", "Città: Nuovo Modello!")
    assert a == g.make_article_id("ai", "  citta nuovo   modello ")
    assert a != g.make_article_id("sport", "Città: Nuovo Modello!")


# ---- Merge / dedup / retention --------------------------------------------

CFG = Config()


def test_merge_dedups_by_id_and_keeps_existing():
    old = art("same", "https://a.example/1", NOW - timedelta(days=1))
    new = art("same", "https://b.example/2", NOW)
    out = g.merge_feed([old], [new], [], NOW, CFG)["articles"]
    assert out == [old]


def test_merge_dedups_by_primary_url():
    old = art("one", "https://a.example/x/", NOW - timedelta(days=1))
    new = art("two", "https://A.example/x?utm_source=tw#frag", NOW)
    out = g.merge_feed([old], [new], [], NOW, CFG)["articles"]
    assert [a["id"] for a in out] == ["one"]


def test_merge_sorts_newest_first():
    a = art("a", "https://a.example", NOW - timedelta(hours=5))
    b = art("b", "https://b.example", NOW)
    out = g.merge_feed([a], [b], [], NOW, CFG)["articles"]
    assert [x["id"] for x in out] == ["b", "a"]


def test_retention_by_age_and_count():
    cfg = Config(max_feed_articles=2, max_feed_age_days=30)
    old = art("old", "https://o.example", NOW - timedelta(days=31))
    fresh = [art(f"n{i}", f"https://n{i}.example", NOW - timedelta(hours=i)) for i in range(3)]
    out = g.merge_feed([old], fresh, [], NOW, cfg)["articles"]
    assert [a["id"] for a in out] == ["n0", "n1"]


def test_merge_feed_topics_and_timestamp():
    topics = [{"id": "ai", "name": "AI", "hint": "x"}]
    feed = g.merge_feed([], [], topics, NOW, CFG)
    assert feed["topics"] == [{"id": "ai", "name": "AI"}]
    assert feed["generated_at"] == iso(NOW)


def test_recent_titles_filters_topic_and_age():
    feed = {"articles": [
        art("keep", "https://1.example", NOW - timedelta(days=2)),
        art("too-old", "https://2.example", NOW - timedelta(days=9)),
        art("other-topic", "https://3.example", NOW, topic="sport"),
    ]}
    assert g.recent_titles(feed, "ai", NOW, 7) == ["keep"]


def test_write_atomic_leaves_no_tmp(tmp_path):
    p = tmp_path / "feed.json"
    g.write_atomic(p, {"x": 1})
    assert json.loads(p.read_text()) == {"x": 1}
    assert list(tmp_path.iterdir()) == [p]


# ---- Pipeline with mocked claude ------------------------------------------

def _cfg(tmp_path, topics):
    tp = tmp_path / "topics.json"
    tp.write_text(json.dumps({"topics": topics}))
    return Config(topics_path=tp, feed_path=tmp_path / "feed.json")


TOPICS = [{"id": "ai", "name": "AI", "hint": ""}, {"id": "sport", "name": "Sport", "hint": ""}]


def test_retry_on_invalid_output(tmp_path, monkeypatch):
    answers = iter(["non json", json.dumps([ARTICLE])])
    calls = []
    monkeypatch.setattr(g, "run_claude", lambda p, c: calls.append(p) or next(answers))
    out = g.generate_for_topic(TOPICS[0], {"articles": []}, NOW, _cfg(tmp_path, TOPICS))
    assert len(calls) == 2 and "ATTENZIONE" in calls[1]
    assert out[0]["topic_id"] == "ai" and out[0]["id"] and out[0]["generated_at"] == iso(NOW)


def test_failing_topic_does_not_break_others(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, TOPICS)

    def fake(prompt, _cfg):
        if '"AI"' in prompt:
            raise g.ClaudeError("boom")
        return json.dumps([ARTICLE])

    monkeypatch.setattr(g, "run_claude", fake)
    assert g.run(cfg, None, dry_run=False) == 0
    feed = json.loads(cfg.feed_path.read_text())
    assert [a["topic_id"] for a in feed["articles"]] == ["sport"]
    assert len(feed["topics"]) == 2


def test_all_topics_failing_returns_nonzero(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, TOPICS)
    monkeypatch.setattr(g, "run_claude", lambda p, c: (_ for _ in ()).throw(g.ClaudeError("x")))
    assert g.run(cfg, None, dry_run=False) == 1
    assert not cfg.feed_path.exists()


def test_dry_run_does_not_write(tmp_path, monkeypatch, capsys):
    cfg = _cfg(tmp_path, TOPICS)
    monkeypatch.setattr(g, "run_claude", lambda p, c: json.dumps([ARTICLE]))
    assert g.run(cfg, "ai", dry_run=True) == 0
    assert not cfg.feed_path.exists()
    assert "Titolo di prova" in capsys.readouterr().out
