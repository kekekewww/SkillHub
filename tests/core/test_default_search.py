"""Semantic ranking is the default. Disposable SQLite and a stubbed model only."""

from server import core, jobs
from test_hub import env as _env
from test_v18 import publish

hub = _env


def test_semantic_default(hub, monkeypatch):
    publish(hub)
    vector = [1.0] + [0.0] * 767
    asked = []

    def embed(text, *_):
        asked.append(text)
        return vector

    monkeypatch.setattr(jobs, "ephemeral_query", embed)

    def search(**extra):
        out = hub("reader", "search", dict(query="visiblemarker", **extra))
        return out["mode"], out["degraded_reasons"], out["total"]

    assert search() == ("lexical_only", ["index_pending"], 2)
    with core.db() as c:
        c.execute(
            "INSERT INTO snapshots SELECT id,? FROM versions", (jobs.PROFILES["embed"],)
        )
    assert asked == []
    assert search() == search(semantic=True) == ("hybrid", [], 2)
    assert asked == ["visiblemarker"] * 2
    assert search(semantic=False) == ("lexical_only", [], 2)
    assert len(asked) == 2
    vector = None
    assert search() == ("lexical_only", ["embedding_unavailable"], 2)
