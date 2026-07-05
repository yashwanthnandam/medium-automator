from pathlib import Path

import pytest

from publisher.history import HistoryStore


@pytest.fixture
def store():
    with HistoryStore(":memory:") as history_store:
        yield history_store


def test_should_skip_true_for_unchanged_successful_publish(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published", medium_url="https://medium.com/x")
    assert store.should_skip("a.md", "h1", "publish", force=False) is True


def test_should_skip_false_for_changed_hash(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    assert store.should_skip("a.md", "h2", "publish", force=False) is False


def test_should_skip_false_when_forced(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    assert store.should_skip("a.md", "h1", "publish", force=True) is False


def test_should_skip_false_for_failed_status(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "failed", error_message="boom")
    assert store.should_skip("a.md", "h1", "publish", force=False) is False


def test_pending_for_bulk_skips_unchanged_retries_failed_includes_new(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    store.record_attempt("b.md", "h2", "publish", "failed", error_message="boom")
    discovered = [(Path("a.md"), "h1"), (Path("b.md"), "h2"), (Path("c.md"), "h3")]
    pending = store.pending_for_bulk(discovered, mode="publish", force=False)
    assert set(pending) == {Path("b.md"), Path("c.md")}


def test_pending_for_bulk_force_includes_everything(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    pending = store.pending_for_bulk([(Path("a.md"), "h1")], mode="publish", force=True)
    assert pending == [Path("a.md")]


def test_update_status_changes_latest_record(store: HistoryStore):
    record_id = store.record_attempt(
        "a.md", "h1", "draft", "draft", medium_url="https://medium.com/draft"
    )
    store.update_status(record_id, "published", medium_url="https://medium.com/final")
    latest = store.get_latest_for_path("a.md")
    assert latest is not None
    assert latest.status.value == "published"
    assert latest.medium_url == "https://medium.com/final"


def test_list_recent_orders_newest_first(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    store.record_attempt("b.md", "h2", "publish", "published")
    assert [r.article_path for r in store.list_recent(limit=10)] == ["b.md", "a.md"]


def test_list_recent_filters_by_status(store: HistoryStore):
    store.record_attempt("a.md", "h1", "publish", "published")
    store.record_attempt("b.md", "h2", "publish", "failed", error_message="x")
    failed_only = store.list_recent(status="failed")
    assert [r.article_path for r in failed_only] == ["b.md"]
