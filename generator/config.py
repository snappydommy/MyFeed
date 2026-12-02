"""Single place to tune generation limits and Claude CLI usage.

Every call to `claude` consumes the Claude subscription quota, so keep these
values conservative. Fewer topics / articles / searches = lower consumption.
"""
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    # --- Paths ---
    topics_path: Path = REPO_ROOT / "data" / "topics.json"
    feed_path: Path = REPO_ROOT / "data" / "feed.json"

    # --- Content limits ---
    min_articles_per_topic: int = 1
    max_articles_per_topic: int = 3
    news_window_hours: int = 48          # only news newer than this
    dedup_window_days: int = 7           # titles passed to Claude as "do not repeat"
    min_words: int = 150
    max_words: int = 250

    # --- Feed retention ---
    max_feed_articles: int = 200
    max_feed_age_days: int = 30

    # --- Claude CLI ---
    claude_bin: str = "claude"
    claude_model: str | None = "sonnet"  # alias; None = CLI default
    claude_effort: str | None = None     # low | medium | high | xhigh | max
    claude_timeout_s: int = 600          # per call
    claude_max_budget_usd: float = 1.0   # per call; hard cap on spending
    claude_tools: str = "WebSearch,WebFetch"


DEFAULT_CONFIG = Config()
