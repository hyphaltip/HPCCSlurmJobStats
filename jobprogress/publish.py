"""Normalize squeue --json records and assemble the data.json snapshot dict.
No file I/O lives here except where explicitly noted (write_snapshot).
"""
import json
import os
import shutil
import time

from . import palette as palette_mod
from . import quotas as quotas_mod
from . import rollup as rollup_mod

SCHEMA_VERSION = 1


def _num(field, default=0):
    """squeue --json wraps numeric values as {'set':bool,'infinite':bool,'number':N}."""
    if isinstance(field, dict):
        if not field.get("set") or field.get("infinite"):
            return default
        return field.get("number", default)
    return field if field is not None else default


def normalize_job(raw, now, mem_used_by_id=None):
    cpus = _num(raw.get("cpus"))

    mem_per_node = _num(raw.get("memory_per_node"))
    mem_per_cpu = _num(raw.get("memory_per_cpu"))
    if mem_per_node:
        mem_mb = mem_per_node
    elif mem_per_cpu:
        mem_mb = mem_per_cpu * cpus
    else:
        mem_mb = 0
    mem_gb = round(mem_mb / 1024, 2)

    job_id = str(raw.get("job_id", ""))
    mem_used_gb = (mem_used_by_id or {}).get(job_id)

    state_list = raw.get("job_state") or ["UNKNOWN"]
    state = state_list[0] if state_list else "UNKNOWN"

    start_time = _num(raw.get("start_time"))
    submit_time = _num(raw.get("submit_time"))
    timelimit_min = _num(raw.get("time_limit"))
    timelimit_s = timelimit_min * 60 if timelimit_min else None

    elapsed_s = (now - start_time) if (state == "RUNNING" and start_time) else 0
    pending_s = (now - submit_time) if (state == "PENDING" and submit_time) else 0

    pct_walltime = None
    if state == "RUNNING" and timelimit_s:
        pct_walltime = round(100 * elapsed_s / timelimit_s, 1)

    nodes = raw.get("nodes") or ""
    node_list = [n for n in nodes.split(",") if n] if isinstance(nodes, str) else list(nodes)

    return {
        "id": job_id,
        "name": raw.get("name", ""),
        "account": raw.get("account", ""),
        "partition": raw.get("partition", ""),
        "state": state,
        "state_reason": raw.get("state_reason") or None,
        "cpus": cpus,
        "mem_gb": mem_gb,
        "mem_used_gb": mem_used_gb,
        "nodes": node_list,
        "elapsed_s": elapsed_s,
        "pending_s": pending_s,
        "timelimit_s": timelimit_s,
        "pct_walltime": pct_walltime,
        "start_epoch": start_time or None,
        "submit_epoch": submit_time or None,
    }


def build_snapshot(user, cluster, raw_jobs, assoc_rows, sinfo_rows, now=None,
                    mem_used_by_id=None):
    now = now or int(time.time())
    jobs = [normalize_job(j, now, mem_used_by_id) for j in raw_jobs]

    running = [j for j in jobs if j["state"] == "RUNNING"]
    pending = [j for j in jobs if j["state"] == "PENDING"]
    other = [j for j in jobs if j["state"] not in ("RUNNING", "PENDING")]

    quota_list = quotas_mod.build_quota_snapshot(assoc_rows, running, pending)

    pending_reasons = {}
    for j in pending:
        r = j["state_reason"] or "Unknown"
        pending_reasons[r] = pending_reasons.get(r, 0) + 1

    groups = rollup_mod.build_groups(jobs)

    part_capacity = []
    for p in sinfo_rows:
        part = p.get("partition", {})
        name = part.get("name")
        if not name:
            continue
        cpus = p.get("cpus", {})
        part_capacity.append({
            "name": name,
            "cpus_alloc": cpus.get("allocated", 0),
            "cpus_idle": cpus.get("idle", 0),
            "cpus_total": cpus.get("total", 0),
        })
    # sinfo returns one row per node-state combination per partition; collapse
    seen = {}
    for row in part_capacity:
        e = seen.setdefault(row["name"], {"name": row["name"], "cpus_alloc": 0,
                                           "cpus_idle": 0, "cpus_total": 0})
        e["cpus_alloc"] += row["cpus_alloc"]
        e["cpus_idle"] += row["cpus_idle"]
        e["cpus_total"] = max(e["cpus_total"], row["cpus_total"])
    part_capacity = sorted(seen.values(), key=lambda r: r["name"])

    mem_by_partition = {}
    for j in running:
        e = mem_by_partition.setdefault(j["partition"], {
            "partition": j["partition"], "mem_req_gb": 0.0, "mem_used_gb": 0.0,
            "jobs_with_usage": 0, "job_count": 0,
        })
        e["mem_req_gb"] += j["mem_gb"]
        e["job_count"] += 1
        if j["mem_used_gb"] is not None:
            e["mem_used_gb"] += j["mem_used_gb"]
            e["jobs_with_usage"] += 1
    for e in mem_by_partition.values():
        e["mem_req_gb"] = round(e["mem_req_gb"], 1)
        e["mem_used_gb"] = round(e["mem_used_gb"], 1) if e["jobs_with_usage"] else None
        del e["jobs_with_usage"]
    memory_by_partition = sorted(mem_by_partition.values(),
                                  key=lambda e: e["mem_req_gb"], reverse=True)

    partition_names = {p["name"] for p in part_capacity} | {j["partition"] for j in jobs if j["partition"]}
    partition_colors = palette_mod.assign_partition_colors(partition_names)

    snapshot = {
        "schema": SCHEMA_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
        "generated_epoch": now,
        "user": user,
        "cluster": cluster,
        "quotas": quota_list,
        "totals": {
            "running": len(running),
            "pending": len(pending),
            "other": len(other),
            "cpus_running": sum(j["cpus"] for j in running),
            "mem_gb_running": round(sum(j["mem_gb"] for j in running), 1),
            "mem_used_gb_running": round(
                sum(j["mem_used_gb"] for j in running if j["mem_used_gb"] is not None), 1
            ) if any(j["mem_used_gb"] is not None for j in running) else None,
        },
        "groups": [
            dict(
                {k: v for k, v in g.items() if k != "jobs"},
                jobs=g["jobs"] if len(g["jobs"]) <= 25 else g["jobs"][:25],
            )
            for g in groups
        ],
        "pending_reasons": pending_reasons,
        "running_jobs": sorted(running, key=lambda j: j.get("pct_walltime") or 0, reverse=True),
        "partition_capacity": part_capacity,
        "memory_by_partition": memory_by_partition,
        "partition_colors": partition_colors,
    }
    return snapshot


def write_snapshot(snapshot, path):
    with open(path, "w") as f:
        json.dump(snapshot, f, indent=1)


_WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
_SHELL_FILES = ("index.html", "manifest.json", "icon.png")


def publish_site(snapshot, publish_dir):
    """Write data.json (always) and copy the static app shell (only if
    missing or changed) into publish_dir. The shell is meant to be written
    once and cached by the phone; only data.json should change on every run.
    """
    os.makedirs(publish_dir, exist_ok=True)
    os.chmod(publish_dir, 0o711)

    for fname in _SHELL_FILES:
        src = os.path.join(_WEB_DIR, fname)
        dst = os.path.join(publish_dir, fname)
        if not os.path.exists(src):
            continue
        if _files_differ(src, dst):
            shutil.copyfile(src, dst)
        os.chmod(dst, 0o644)

    htaccess = os.path.join(publish_dir, ".htaccess")
    if not os.path.exists(htaccess):
        with open(htaccess, "w") as f:
            f.write("Header set X-Robots-Tag \"noindex, nofollow\"\n"
                    "Options -Indexes\n")
        os.chmod(htaccess, 0o644)

    data_path = os.path.join(publish_dir, "data.json")
    write_snapshot(snapshot, data_path)
    os.chmod(data_path, 0o644)
    return data_path


def _files_differ(src, dst):
    if not os.path.exists(dst):
        return True
    with open(src, "rb") as f:
        a = f.read()
    with open(dst, "rb") as f:
        b = f.read()
    return a != b
