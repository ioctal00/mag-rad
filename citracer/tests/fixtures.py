from __future__ import annotations

from typing import Any

REMOTE_SQL = "SELECT tenant_id, count(*) FROM public.events GROUP BY tenant_id"
TASK_SQL = "SELECT tenant_id, count(*) FROM public.events_102 GROUP BY tenant_id"


def plan(node_type: str, **properties: Any) -> dict[str, Any]:
    return {"Plan": {"Node Type": node_type, **properties}}


def trace_bundle(*, task_rows: tuple[int, int] = (100, 100)) -> dict[str, Any]:
    tasks = [
        {
            "Task ID": str(index),
            "Shard ID": str(101 + index),
            "Node": f"host=10.0.0.{index} port=5432 dbname=app",
            "Query": TASK_SQL.replace("102", str(101 + index)),
            "Tuple data received from node": f"{rows * 8} bytes",
            "Remote Plan": [],
        }
        for index, rows in enumerate(task_rows, start=1)
    ]
    worker_plans = [
        {
            "region": "eu",
            "global_pid": "1001",
            "worker_pid": str(7100 + index),
            "query_id": str(9000 + index),
            "query_text": TASK_SQL.replace("102", str(101 + index)),
            "worker_endpoint": f"10.0.0.{index}",
            "worker_host": f"eu-worker-{index}",
            "started_at_unix": 1000.004 + index * 0.001,
            "finished_at_unix": 1000.018 + index * 0.002,
            "duration_ms": 14 + index,
            "timing_source": "auto_explain_log_epoch_and_duration",
            "plan": plan(
                "Aggregate",
                **{
                    "Actual Rows": 5,
                    "Actual Total Time": 8 + index,
                    "Temp Written Blocks": 0,
                    "Plans": [
                        {
                            "Node Type": "Seq Scan",
                            "Relation Name": f"events_{101 + index}",
                            "Actual Rows": rows,
                            "Actual Total Time": 5 + index,
                            "Temp Written Blocks": 0,
                        }
                    ],
                },
            ),
        }
        for index, rows in enumerate(task_rows, start=1)
    ]
    return {
        "trace_token": "trace-a",
        "instrumentation": {
            "operator_timing_requested": False,
            "buffers": True,
            "host_metrics_query_attributed": False,
        },
        "query_timing": {
            "gac_started_at_unix": 1000.0,
            "gac_finished_at_unix": 1000.025,
            "gac_duration_ms": 25.0,
            "source": "gac_clock_timestamp_markers",
        },
        "fdw_async_context": {
            "enable_async_append": True,
            "servers": [{"server_name": "eu_citus", "async_capable": True}],
            "foreign_table_overrides": [],
        },
        "topology": {
            "gac": {"machine_id": "gac-1", "host": "gac"},
            "regions": {
                "eu": {
                    "coordinator": {"machine_id": "eu-coordinator-1", "host": "eu-coord"}
                }
            },
        },
        "gac_plan": plan(
            "Aggregate",
            **{
                "Actual Rows": 5,
                "Actual Total Time": 25,
                "Temp Written Blocks": 0,
                "Plans": [
                    {
                        "Node Type": "Foreign Scan",
                        "Schema": "fdw_eu",
                        "Relation Name": "events",
                        "Remote SQL": REMOTE_SQL,
                        "Actual Rows": 10,
                        "Actual Total Time": 20,
                        "Temp Written Blocks": 0,
                    }
                ],
            },
        ),
        "regional_plans": [
            {
                "region": "eu",
                "application_name": "trace-a-eu",
                "source_remote_sql": REMOTE_SQL,
                "global_pid": "1001",
                "coordinator_pid": "5001",
                "started_at_unix": 1000.002,
                "finished_at_unix": 1000.022,
                "duration_ms": 20.0,
                "timing_source": "auto_explain_log_epoch_and_duration",
                "plan": plan(
                    "Custom Scan",
                    **{
                        "Custom Plan Provider": "Citus Adaptive",
                        "Actual Rows": 10,
                        "Actual Total Time": 18,
                        "Distributed Query": {"Job": {"Task Count": 2, "Tasks": tasks}},
                    },
                ),
            }
        ],
        "worker_actual_plans": worker_plans,
        "physical_observations": [
            {
                "machine_id": "eu-worker-1",
                "name": "cpu_utilization",
                "value": 0.7,
                "scope": "host_window",
            }
        ],
    }
