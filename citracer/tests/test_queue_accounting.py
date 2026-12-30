"""Transport totals must distinguish observed loss from missing evidence."""

import json

from citracer.agent.assemble import summarize_capture_quality
from citracer.agent.config import NodeAgentConfig
from citracer.agent.collectors import (
    CollectorContext,
    HOOK_QUEUE_COUNTERS,
    PostgresHookEventCollector,
    hook_queue_drained,
    hook_queue_status_delta,
    hook_transport_loss_summary,
)


def snapshot(**changes):
    return {**dict.fromkeys(HOOK_QUEUE_COUNTERS, 0), "depth": 0, **changes}


def quality(*deltas):
    payload = {
        "plan_source": "postgres_executor_hook",
        "capture_diagnostics": [
            {"artifact": "postgres-hook-events.json", "queue_status_delta": delta}
            for delta in deltas
        ],
    }
    return summarize_capture_quality({"eu": payload}, {})


def test_count_each_rejected_event_once():
    delta = hook_queue_status_delta(
        snapshot(dropped_full=2),
        snapshot(
            dropped_full=5,
            dropped_window_budget=1,
            dropped_spool_guard=2,
            spool_guard_trips=1,
            target_enqueue_waits=8,
            target_enqueue_timeouts=4,
            dropped_oversize=3,
            events_lost_on_write=5,
            write_failures=1,
        ),
    )
    summary = hook_transport_loss_summary(delta)
    assert summary["queue_drops"] == 3 + 1 + 2 + 4
    assert summary["oversized_plan_drops"] == 3
    assert summary["events_lost_on_write"] == 5
    assert summary["status"] == "loss_observed"
    assert quality(delta)["hook_loss_nodes"] == ["eu"]


def test_wait_for_capacity_without_loss():
    delta = hook_queue_status_delta(snapshot(), snapshot(target_enqueue_waits=3))
    assert hook_transport_loss_summary(delta)["queue_drops"] == 0
    assert quality(delta)["status"] == "complete"


def test_reset_or_recreated_queue_is_not_evidence_of_zero_losses():
    for before, after in (
        (snapshot(enqueued=22), snapshot(enqueued=2)),
        (snapshot(queue_started_at_unix=1234), snapshot(queue_started_at_unix=1240)),
        (snapshot(), snapshot(queue_started_at_unix=1240)),
    ):
        delta = hook_queue_status_delta(before, after)
        assert delta["counter_reset_detected"]
        summary = hook_transport_loss_summary(delta)
        assert summary["status"] == "unknown"
        assert summary["queue_drops"] is None
        assert quality(delta)["hook_loss_unknown_nodes"] == ["eu"]
        assert quality(delta)["status"] == "partial"


def test_loss_can_be_known_even_if_exact_count_is_not():
    delta = hook_queue_status_delta(snapshot(persisted=20), snapshot(dropped_full=3))
    assert hook_transport_loss_summary(delta)["queue_drops"] is None
    assert quality(delta)["hook_loss_nodes"] == ["eu"]
    assert quality(delta)["hook_loss_unknown_nodes"] == ["eu"]


def test_each_hook_artifact_needs_its_own_pair_of_counters():
    delta = hook_queue_status_delta(snapshot(), snapshot())
    assert quality(None, delta)["status"] == "partial"
    assert quality(delta, None)["hook_loss_unknown_nodes"] == ["eu"]


def test_missing_counter_does_not_mean_no_loss():
    incomplete = snapshot()
    del incomplete["dropped_full"]
    delta = hook_queue_status_delta(snapshot(), incomplete)
    assert hook_transport_loss_summary(delta)["status"] == "unknown"
    assert quality(delta)["status"] == "partial"


def test_drain_requires_positive_evidence_of_an_empty_queue_after_stop():
    for stats in (None, {}, {"sampled_at_unix": 101}, snapshot(sampled_at_unix=99),
                  snapshot(sampled_at_unix="bad"), snapshot(sampled_at_unix=101, depth=1)):
        assert not hook_queue_drained(stats, 100)
    assert hook_queue_drained(snapshot(sampled_at_unix=101), 100)


def test_late_status_cannot_confirm_an_earlier_file_scan(tmp_path, monkeypatch):
    spool = tmp_path / "spool"
    capture = tmp_path / "capture"
    spool.mkdir()
    capture.mkdir()
    config = NodeAgentConfig(
        node_id="eu-worker-1", logical_region="eu", node_role="worker",
        spool_dir=tmp_path / "agent", auth_required=False,
        enabled_collectors=frozenset({"postgres_hook_events"}), postgres_hook_spool_dir=spool,
    )
    status = spool / "citracer-status.json"
    old = snapshot(sampled_at_unix=1)
    status.write_text(json.dumps(old))
    running = PostgresHookEventCollector().start(
        CollectorContext(config, "capture-a", (), capture), {"mode": "worker"}
    )

    def delayed_status(source, *, sampled_after, timeout_seconds):
        status.write_text(json.dumps(snapshot(sampled_at_unix=sampled_after + 1)))
        return old

    monkeypatch.setattr("citracer.agent.collectors.wait_for_hook_queue", delayed_status)
    running.stop()
    payload = json.loads((capture / "postgres-hook-events.json").read_text())
    assert payload["queue_status_delta"]["drain_unconfirmed"]
    assert payload["transport_loss"]["queue_drops"] is None
    assert quality(payload["queue_status_delta"])["status"] == "partial"
