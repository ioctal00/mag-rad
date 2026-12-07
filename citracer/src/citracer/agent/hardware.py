from __future__ import annotations

import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from citracer.core.model import digest, json_value

HARDWARE_INVENTORY_SCHEMA = "citracer-hardware-inventory-v1"
HARDWARE_CONTEXT_SCHEMA = "citracer-hardware-context-v1"
CPU_DIRECTORY_RE = re.compile(r"^cpu([0-9]+)$")
PSEUDO_BLOCK_PREFIXES = ("loop", "ram", "zram")


def collect_hardware_inventory(
    node: Mapping[str, Any],
    *,
    proc_root: Path = Path("/proc"),
    sys_root: Path = Path("/sys"),
) -> dict[str, Any]:
    memory = memory_inventory(proc_root)
    cpu = cpu_inventory(proc_root, sys_root)
    storage = storage_inventory(sys_root)
    network = network_inventory(sys_root)
    stable = {
        "memory": memory["stable"],
        "cpu": cpu["stable"],
        "storage": storage["stable"],
        "network": network["stable"],
    }
    return {
        "schema_version": HARDWARE_INVENTORY_SCHEMA,
        "inventory_id": f"hardware-node:{digest(stable)}",
        "sampled_at_unix": time.time(),
        "node": json_value(node),
        "stable": stable,
        "sampled_state": {
            "cpu": cpu["sampled_state"],
            "network": network["sampled_state"],
        },
        "collection": {
            "scope": "node_local_linux_inventory",
            "privileged_commands_used": False,
            "benchmarks_executed": False,
            "sources": ["/proc", "/sys"],
        },
    }


def build_hardware_context(responses: Mapping[str, Any]) -> dict[str, Any]:
    nodes: dict[str, Any] = {}
    failures: dict[str, Any] = {}
    for node_id, response in sorted(responses.items()):
        if (
            isinstance(response, Mapping)
            and response.get("schema_version") == HARDWARE_INVENTORY_SCHEMA
        ):
            nodes[str(node_id)] = json_value(response)
        else:
            failures[str(node_id)] = json_value(response)
    stable_nodes = {
        node_id: {
            "node": inventory.get("node"),
            "stable": inventory.get("stable"),
        }
        for node_id, inventory in nodes.items()
    }
    availability = (
        "observed"
        if nodes and not failures
        else "partial"
        if nodes
        else "unavailable"
    )
    hardware = {
        "schema_version": HARDWARE_CONTEXT_SCHEMA,
        "inventory_id": f"hardware-cluster:{digest(stable_nodes)}",
        "refreshed_at_unix": time.time(),
        "availability": availability,
        "nodes": nodes,
        "failures": failures,
        "refresh_policy": "manual_or_cluster_membership_change",
    }
    return {
        "schema_version": "citracer-execution-context-v1",
        "hardware": hardware,
    }


def memory_inventory(proc_root: Path) -> dict[str, Any]:
    values = parse_key_values(read_text(proc_root / "meminfo"))
    total_kib = integer_prefix(values.get("MemTotal"))
    stable = {
        "capacity_bytes": measurement(
            total_kib * 1024 if total_kib is not None else None,
            source="/proc/meminfo:MemTotal",
            reason_code="memtotal_not_exposed" if total_kib is None else None,
        ),
        "module_technology": unavailable(
            "memory_module_type_requires_privileged_or_provider_inventory"
        ),
        "module_speed_mhz": unavailable(
            "memory_module_speed_requires_privileged_or_provider_inventory"
        ),
    }
    return {"stable": stable}


def cpu_inventory(proc_root: Path, sys_root: Path) -> dict[str, Any]:
    records = parse_cpuinfo(read_text(proc_root / "cpuinfo"))
    by_processor = {
        integer_prefix(record.get("processor")): record
        for record in records
        if integer_prefix(record.get("processor")) is not None
    }
    cpu_root = sys_root / "devices/system/cpu"
    indexes = sorted(
        {
            int(match.group(1))
            for path in cpu_root.glob("cpu[0-9]*")
            if (match := CPU_DIRECTORY_RE.fullmatch(path.name))
        }
        | {index for index in by_processor if index is not None}
    )
    logical_cpus: list[dict[str, Any]] = []
    sampled_frequencies: list[dict[str, Any]] = []
    visible_cores: set[tuple[str, str]] = set()
    models: set[str] = set()
    for index in indexes:
        record = by_processor.get(index, {})
        cpu_path = cpu_root / f"cpu{index}"
        package_id = stripped(read_text(cpu_path / "topology/physical_package_id"))
        core_id = stripped(read_text(cpu_path / "topology/core_id"))
        if not package_id:
            package_id = record.get("physical id")
        if not core_id:
            core_id = record.get("core id")
        if package_id is not None and core_id is not None:
            visible_cores.add((str(package_id), str(core_id)))
        model = str(record.get("model name") or "").strip()
        if model:
            models.add(model)
        maximum_khz = read_integer(cpu_path / "cpufreq/cpuinfo_max_freq")
        minimum_khz = read_integer(cpu_path / "cpufreq/cpuinfo_min_freq")
        current_khz = read_integer(cpu_path / "cpufreq/scaling_cur_freq")
        current_mhz = (
            current_khz / 1000.0
            if current_khz is not None
            else float_prefix(record.get("cpu MHz"))
        )
        logical_cpus.append(
            {
                "logical_cpu": index,
                "guest_package_id": package_id,
                "guest_core_id": core_id,
                "max_frequency_mhz": maximum_khz / 1000.0 if maximum_khz else None,
                "min_frequency_mhz": minimum_khz / 1000.0 if minimum_khz else None,
            }
        )
        sampled_frequencies.append(
            {
                "logical_cpu": index,
                "reported_current_frequency_mhz": current_mhz,
                "availability": "observed" if current_mhz is not None else "unavailable",
            }
        )
    vcpu_count = len(indexes) or os.cpu_count()
    stable = {
        "vcpu_count": measurement(
            vcpu_count,
            source="/sys/devices/system/cpu and /proc/cpuinfo",
            reason_code="logical_cpu_topology_not_exposed" if vcpu_count is None else None,
        ),
        "guest_visible_core_count": measurement(
            len(visible_cores) if visible_cores else None,
            source="Linux guest CPU topology",
            reason_code="guest_core_topology_not_exposed" if not visible_cores else None,
        ),
        "physical_host_core_count": unavailable(
            "physical_host_topology_not_reliably_visible_from_guest"
        ),
        "model_names": sorted(models),
        "logical_cpus": logical_cpus,
    }
    return {
        "stable": stable,
        "sampled_state": {
            "frequencies": sampled_frequencies,
            "note": "Reported current MHz is dynamic and excluded from inventory identity.",
        },
    }


def storage_inventory(sys_root: Path) -> dict[str, Any]:
    devices: list[dict[str, Any]] = []
    block_root = sys_root / "class/block"
    for path in sorted(block_root.glob("*"), key=lambda item: item.name):
        if path.name.startswith(PSEUDO_BLOCK_PREFIXES) or (path / "partition").exists():
            continue
        sectors = read_integer(path / "size")
        rotational = read_integer(path / "queue/rotational")
        medium = block_medium(path.name, rotational)
        devices.append(
            {
                "name": path.name,
                "capacity_bytes": sectors * 512 if sectors is not None else None,
                "model": stripped(read_text(path / "device/model")),
                "vendor": stripped(read_text(path / "device/vendor")),
                "medium": medium,
                "rotational": bool(rotational) if rotational in {0, 1} else None,
                "logical_block_bytes": read_integer(path / "queue/logical_block_size"),
                "physical_block_bytes": read_integer(path / "queue/physical_block_size"),
                "scheduler": stripped(read_text(path / "queue/scheduler")),
                "io_throughput_bytes_per_second": None,
                "io_throughput_availability": "unsupported",
                "io_throughput_reason_code": "inventory_does_not_run_storage_benchmarks",
            }
        )
    return {
        "stable": {
            "devices": devices,
            "availability": "observed" if devices else "unavailable",
            "reason_code": None if devices else "block_devices_not_exposed",
        }
    }


def network_inventory(sys_root: Path) -> dict[str, Any]:
    interfaces: list[dict[str, Any]] = []
    sampled: list[dict[str, Any]] = []
    network_root = sys_root / "class/net"
    for path in sorted(network_root.glob("*"), key=lambda item: item.name):
        interface_type = read_integer(path / "type")
        resolved = str(path.resolve())
        interfaces.append(
            {
                "name": path.name,
                "type": interface_type,
                "loopback": path.name == "lo" or interface_type == 772,
                "virtual": "/virtual/" in resolved,
                "mtu_bytes": read_integer(path / "mtu"),
            }
        )
        speed = read_integer(path / "speed")
        sampled.append(
            {
                "name": path.name,
                "operstate": stripped(read_text(path / "operstate")),
                "negotiated_speed_mbps": speed if speed is not None and speed >= 0 else None,
                "speed_availability": (
                    "observed" if speed is not None and speed >= 0 else "unavailable"
                ),
                "speed_reason_code": (
                    None
                    if speed is not None and speed >= 0
                    else "interface_speed_not_exposed_by_driver"
                ),
            }
        )
    return {
        "stable": {
            "interfaces": interfaces,
            "availability": "observed" if interfaces else "unavailable",
            "reason_code": None if interfaces else "network_interfaces_not_exposed",
        },
        "sampled_state": {
            "interfaces": sampled,
            "note": "Negotiated interface speed and operstate are sampled, not benchmarks.",
        },
    }


def block_medium(name: str, rotational: int | None) -> dict[str, Any]:
    if name.startswith("nvme"):
        return measurement("nvme", source="Linux block device identity")
    if rotational == 1:
        return measurement("hdd", source="/sys/class/block/*/queue/rotational")
    if rotational == 0:
        return {
            "value": "non_rotational_or_virtual",
            "availability": "observed",
            "measurement_kind": "proxy",
            "source": "/sys/class/block/*/queue/rotational",
            "reason_code": "guest_cannot_distinguish_ssd_from_virtual_backend",
        }
    return unavailable("block_medium_not_exposed")


def measurement(
    value: Any,
    *,
    source: str,
    reason_code: str | None = None,
) -> dict[str, Any]:
    return {
        "value": value,
        "availability": "observed" if value is not None else "unavailable",
        "measurement_kind": "observed" if value is not None else "unavailable",
        "source": source,
        "reason_code": reason_code,
    }


def unavailable(reason_code: str) -> dict[str, Any]:
    return {
        "value": None,
        "availability": "unsupported",
        "measurement_kind": "unavailable",
        "source": None,
        "reason_code": reason_code,
    }


def parse_cpuinfo(value: str | None) -> list[dict[str, str]]:
    if not value:
        return []
    records: list[dict[str, str]] = []
    for block in re.split(r"\n\s*\n", value.strip()):
        record = parse_key_values(block)
        if record:
            records.append(record)
    return records


def parse_key_values(value: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in (value or "").splitlines():
        key, separator, item = line.partition(":")
        if separator:
            result[key.strip()] = item.strip()
    return result


def integer_prefix(value: Any) -> int | None:
    match = re.match(r"^[+-]?\d+", str(value or "").strip())
    return int(match.group(0)) if match else None


def float_prefix(value: Any) -> float | None:
    match = re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)", str(value or "").strip())
    return float(match.group(0)) if match else None


def read_integer(path: Path) -> int | None:
    return integer_prefix(read_text(path))


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def stripped(value: str | None) -> str | None:
    result = str(value or "").strip()
    return result or None
