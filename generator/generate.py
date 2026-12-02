#!/usr/bin/env python3
"""NewsFeed AI generator.

For each topic in data/topics.json, ask Claude (Claude Code CLI, headless, with
web search) for fresh articles, validate them and merge them into data/feed.json.

Usage:
    python generator/generate.py                      # all topics, write feed.json
    python generator/generate.py --dry-run --topic ai # one topic, print only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DEFAULT_CONFIG, Config  # noqa: E402

log = logging.getLogger("generator")


class ClaudeError(Exception):
    """The claude CLI failed, timed out or reported an error."""


class InvalidOutputError(Exception):
    """Claude answered, but the answer is not the JSON we asked for."""


# --------------------------------------------------------------------------
# Prompt
# --------------------------------------------------------------------------

def build_prompt(topic: dict, today: datetime, recent_titles: list[str], cfg: Config) -> str:
    banned = "\n".join(f"- {t}" for t in recent_titles) or "(nessuno)"
    return f"""Sei un redattore giornalistico. Data odierna: {today.strftime('%Y-%m-%d')} (UTC).

Argomento: "{topic['name']}" ({topic.get('hint', '')}).

Usa la ricerca web per trovare notizie su questo argomento pubblicate ESCLUSIVAMENTE nelle ultime {cfg.news_window_hours} ore.
Scrivi da {cfg.min_articles_per_topic} a {cfg.max_articles_per_topic} articoli, ciascuno su una notizia distinta e rilevante.
Se le notizie recenti sono poche, scrivi meno articoli: mai riempitivi o su notizie vecchie. Cerca con insistenza (più ricerche con query diverse) prima di concludere che non ci sono notizie; restituisci [] solo se davvero non esiste alcuna notizia recente e rilevante.

Titoli già pubblicati negli ultimi {cfg.dedup_window_days} giorni su questo argomento: NON ripetere queste notizie.
{banned}

Requisiti degli articoli:
- Lingua: italiano, tono giornalistico neutrale.
- Lunghezza del corpo: {cfg.min_words}-{cfg.max_words} parole, in paragrafi brevi separati da una riga vuota.
- Ogni articolo ha un titolo e un sommario di una sola riga.
- Rielabora i contenuti con parole tue: non copiare testo dalle fonti; citazioni brevi solo se essenziali.
- Almeno 2 fonti per articolo quando possibile, riportate come URL reali che hai effettivamente consultato.
- NON inventare fatti né URL: se un dato non è verificato nelle fonti, non scriverlo.

Output: rispondi con UN SOLO array JSON valido, senza markdown, senza code fence e senza testo prima o dopo. Schema di ogni elemento:
{{"title": str, "summary": str, "body": str, "sources": [{{"title": str, "url": str}}], "published_at": "data ISO-8601 della notizia"}}
"""


# --------------------------------------------------------------------------
# Claude CLI
# --------------------------------------------------------------------------

def run_claude(prompt: str, cfg: Config) -> str:
    """Run `claude -p` headless and return the model's text answer.

    The prompt is sent via stdin: `--tools` takes a variadic list and could
    swallow a positional prompt.
    """
    cmd = [
        cfg.claude_bin, "-p",
        "--output-format", "json",
        "--tools", cfg.claude_tools,
        "--allowedTools", cfg.claude_tools,
        "--max-budget-usd", str(cfg.claude_max_budget_usd),
        "--no-session-persistence",
    ]
    if cfg.claude_model:
        cmd += ["--model", cfg.claude_model]
    if cfg.claude_effort:
        cmd += ["--effort", cfg.claude_effort]

    try:
        # Neutral cwd so the CLI does not pick up this repo's project files.
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                cmd, input=prompt, capture_output=True, text=True,
                timeout=cfg.claude_timeout_s, cwd=tmp,
            )
    except subprocess.TimeoutExpired as e:
        raise ClaudeError(f"claude timed out after {cfg.claude_timeout_s}s") from e
    except FileNotFoundError as e:
        raise ClaudeError(f"claude binary not found: {cfg.claude_bin}") from e

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise ClaudeError(
            f"claude returned non-JSON output (exit {proc.returncode}): "
            f"{(proc.stderr or proc.stdout)[:300]!r}"
        ) from e

    log.info(
        "claude finished: turns=%s cost=$%s",
        payload.get("num_turns"), payload.get("total_cost_usd"),
    )
    if proc.returncode != 0 or payload.get("is_error") or payload.get("subtype") != "success":
        raise ClaudeError(
            f"claude error: subtype={payload.get('subtype')} "
            f"result={str(payload.get('result'))[:300]!r}"
        )
    return str(payload.get("result", ""))


# --------------------------------------------------------------------------
# Parsing & validation
# --------------------------------------------------------------------------

def extract_json_array(text: str) -> list:
    """Extract a JSON array from text that may have fences or surrounding prose."""
    text = text.strip()
    decoder = json.JSONDecoder()
    # Try every '[' as a possible start; raw_decode ignores trailing text.
    for match in re.finditer(r"\[", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, list):
            return value
    raise InvalidOutputError("no valid JSON array found in output")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_articles(raw: list, now: datetime, max_items: int) -> list[dict]:
    """Keep well-formed articles only; drop the rest (logging why)."""
    valid: list[dict] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            log.warning("article %d dropped: not an object", i)
            continue
        title, summary, body = (str(item.get(k) or "").strip() for k in ("title", "summary", "body"))
        if not (title and summary and body):
            log.warning("article %d dropped: missing title/summary/body", i)
            continue
        sources = []
        for s in item.get("sources") or []:
            url = str(s.get("url") or "").strip() if isinstance(s, dict) else ""
            if url.startswith(("http://", "https://")):
                sources.append({"title": str(s.get("title") or url).strip(), "url": url})
        if not sources:
            log.warning("article %d dropped: no valid source URL (%s)", i, title)
            continue
        published = _parse_iso(item.get("published_at")) or now
        valid.append({
            "title": title, "summary": summary, "body": body,
            "sources": sources, "published_at": _iso(published),
        })
    return valid[:max_items]


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def make_article_id(topic_id: str, title: str) -> str:
    digest = hashlib.sha1(f"{topic_id}:{normalize_title(title)}".encode()).hexdigest()
    return digest[:16]


def normalize_url(url: str) -> str:
    """Canonical form for duplicate detection (no fragment, tracking params, trailing slash)."""
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")]
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def enrich(articles: list[dict], topic_id: str, now: datetime) -> list[dict]:
    return [
        {"id": make_article_id(topic_id, a["title"]), "topic_id": topic_id, **a, "generated_at": _iso(now)}
        for a in articles
    ]


# --------------------------------------------------------------------------
# Feed merge / retention
# --------------------------------------------------------------------------

def load_feed(path: Path) -> dict:
    if not path.exists():
        return {"articles": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("articles"), list):
            return data
    except json.JSONDecodeError:
        pass
    log.warning("existing feed at %s is unreadable; starting from scratch", path)
    return {"articles": []}


def recent_titles(feed: dict, topic_id: str, now: datetime, days: int) -> list[str]:
    cutoff = now - timedelta(days=days)
    return [
        a["title"] for a in feed.get("articles", [])
        if a.get("topic_id") == topic_id and a.get("title")
        and (_parse_iso(a.get("generated_at")) or cutoff) >= cutoff
    ]


def apply_retention(articles: list[dict], now: datetime, max_items: int, max_age_days: int) -> list[dict]:
    cutoff = now - timedelta(days=max_age_days)
    kept = [a for a in articles if (_parse_iso(a.get("generated_at")) or now) >= cutoff]
    return kept[:max_items]  # assumes already sorted newest first


def merge_feed(existing: list[dict], new: list[dict], topics: list[dict],
               now: datetime, cfg: Config) -> dict:
    """Merge, dedup by id and primary source URL, sort, apply retention."""
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    merged: list[dict] = []
    # Existing articles first, so on a duplicate the older one wins.
    for article in [*existing, *new]:
        primary = normalize_url(article["sources"][0]["url"]) if article.get("sources") else None
        if article.get("id") in seen_ids or (primary and primary in seen_urls):
            continue
        seen_ids.add(article["id"])
        if primary:
            seen_urls.add(primary)
        merged.append(article)
    merged.sort(key=lambda a: a.get("generated_at", ""), reverse=True)
    merged = apply_retention(merged, now, cfg.max_feed_articles, cfg.max_feed_age_days)
    return {
        "generated_at": _iso(now),
        "topics": [{"id": t["id"], "name": t["name"]} for t in topics],
        "articles": merged,
    }


def write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------
# Per-topic pipeline
# --------------------------------------------------------------------------

def generate_for_topic(topic: dict, feed: dict, now: datetime, cfg: Config) -> list[dict]:
    """Return new enriched articles for a topic. Raises on failure."""
    prompt = build_prompt(topic, now, recent_titles(feed, topic["id"], now, cfg.dedup_window_days), cfg)
    output = run_claude(prompt, cfg)
    try:
        raw = extract_json_array(output)
    except InvalidOutputError as first_error:
        log.warning("[%s] invalid output (%s); retrying once", topic["id"], first_error)
        correction = (
            f"{prompt}\n\nATTENZIONE: la tua risposta precedente non era un array JSON valido "
            f"({first_error}). Rispondi ORA solo con l'array JSON, senza altro testo."
        )
        raw = extract_json_array(run_claude(correction, cfg))  # a second failure propagates
    articles = validate_articles(raw, now, cfg.max_articles_per_topic)
    return enrich(articles, topic["id"], now)


def load_topics(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    topics = data.get("topics", [])
    for t in topics:
        if not t.get("id") or not t.get("name"):
            raise ValueError(f"topic missing id or name: {t}")
    return topics


def run(cfg: Config, topic_id: str | None, dry_run: bool) -> int:
    topics = load_topics(cfg.topics_path)
    selected = [t for t in topics if topic_id in (None, t["id"])]
    if not selected:
        log.error("topic %r not found in %s", topic_id, cfg.topics_path)
        return 2

    now = datetime.now(timezone.utc)
    feed = load_feed(cfg.feed_path)
    new_articles: list[dict] = []
    failures = 0

    for topic in selected:
        log.info("[%s] generating...", topic["id"])
        try:
            articles = generate_for_topic(topic, feed, now, cfg)
        except (ClaudeError, InvalidOutputError) as e:
            failures += 1
            log.error("[%s] failed: %s", topic["id"], e)
            continue
        log.info("[%s] %d article(s)", topic["id"], len(articles))
        new_articles += articles

    if dry_run:
        print(json.dumps(new_articles, ensure_ascii=False, indent=2))
        log.info("dry run: feed not written")
    elif failures < len(selected):
        # Keep the full topic list in feed.json even when only one topic was run.
        result = merge_feed(feed.get("articles", []), new_articles, topics, now, cfg)
        write_atomic(cfg.feed_path, result)
        log.info("wrote %s (%d articles total)", cfg.feed_path, len(result["articles"]))

    return 1 if failures == len(selected) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the NewsFeed AI feed.")
    parser.add_argument("--dry-run", action="store_true", help="print articles, do not write feed.json")
    parser.add_argument("--topic", help="only run this topic id")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    return run(DEFAULT_CONFIG, args.topic, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
