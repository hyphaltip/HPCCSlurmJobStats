"""Parse sacctmgr association limits and match running jobs against them.

The binding constraint for AssocGrpCpuLimit-style pending reasons is usually
the *account-wide* row (partition == ""), which applies across all partitions
an account can submit to. Partition-specific rows (e.g. stajichlab|highclock)
are a second, tighter limit that only applies within that partition. A job is
bound by whichever cap its account/partition combination is closest to.
"""

_MEM_UNITS = {"": 1 / 1024, "M": 1 / 1024, "G": 1, "T": 1024, "K": 1 / (1024 * 1024)}


def _parse_tres(tres_str):
    """'cpu=384,mem=1T' -> {'cpu': 384, 'mem_gb': 1024.0}"""
    result = {}
    if not tres_str:
        return result
    for part in tres_str.split(","):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "cpu":
            try:
                result["cpu"] = int(val)
            except ValueError:
                pass
        elif key == "mem":
            num = val.rstrip("KMGT")
            unit = val[len(num):] or ""
            try:
                result["mem_gb"] = float(num) * _MEM_UNITS.get(unit, 1 / 1024)
            except ValueError:
                pass
        elif key.startswith("gres/gpu"):
            try:
                result["gpu"] = int(val)
            except ValueError:
                pass
    return result


def build_limits(assoc_rows):
    """Returns {(account, partition_or_None): {'cpu': int, 'mem_gb': float, ...}}
    using GrpTRES (falls back to MaxTRES if GrpTRES is absent for that row).
    partition is None for the account-wide row.
    """
    limits = {}
    for row in assoc_rows:
        tres = _parse_tres(row["grp_tres"]) or _parse_tres(row["max_tres"])
        if not tres:
            continue
        partition = row["partition"] or None
        limits[(row["account"], partition)] = tres
    return limits


def compute_usage(running_jobs, specific_partitions):
    """running_jobs: list of {'account','partition','cpus','mem_gb'}.
    specific_partitions: {account: {partition names that have their own
    GrpTRES row}} -- these partitions are billed against *their own* row only.

    Returns usage keyed by (account, partition) for *every* partition seen --
    never collapsed to (account, None) -- so callers can always show which
    partition (epyc, batch, stajichlab, ...) a job's cpus actually ran on.
    Partitions with no dedicated GrpTRES row of their own instead draw from
    the shared account-wide pool; `specific_partitions` is what a caller uses
    to know which partitions share that pool versus have an independent cap.
    """
    usage = {}

    def add(key, cpus, mem_gb):
        u = usage.setdefault(key, {"cpu": 0, "mem_gb": 0.0, "job_count": 0})
        u["cpu"] += cpus
        u["mem_gb"] += mem_gb
        u["job_count"] += 1

    for j in running_jobs:
        account, partition = j["account"], j["partition"]
        add((account, partition), j["cpus"], j["mem_gb"])

    return usage


def pending_counts_by_key(pending_jobs):
    """Count pending jobs blocked per (account, partition), so each partition
    row can report how many of its own jobs are stuck."""
    counts = {}
    for j in pending_jobs:
        if not j.get("blocked_by_quota"):
            continue
        key = (j["account"], j["partition"])
        counts[key] = counts.get(key, 0) + 1
    return counts


QUOTA_PENDING_REASONS = {"AssocGrpCpuLimit", "AssocGrpCPUMinutesLimit",
                          "AssocGrpMemLimit", "AssocGrpGRES"}


def build_quota_snapshot(assoc_rows, running_jobs, pending_jobs):
    """Top-level entry point: returns a list of quota dicts ready for the
    'quotas' section of data.json, one row per (account, partition) actually
    seen in the queue, sorted by cpu_pct descending (most saturated first).

    Partitions that share an account-wide pool (no GrpTRES row of their own,
    e.g. epyc/batch/exfab under 'stajichlab') each get their own row showing
    their own usage, but all carry the same shared cpu_limit and a
    `shared_pool` marker naming the sibling partitions -- so epyc reads as
    its own thing pending on the same pool as batch/exfab, not as a single
    row mislabeled just 'stajichlab'.
    """
    limits = build_limits(assoc_rows)

    # An association row scopes a partition to its own pool even when it
    # carries no GrpTRES cap (unlimited) -- it must still be excluded from
    # the account-wide blank-partition bucket, so this is derived from every
    # assoc row, not just the ones build_limits kept.
    specific_partitions = {}
    for row in assoc_rows:
        if row["partition"]:
            specific_partitions.setdefault(row["account"], set()).add(row["partition"])

    usage = compute_usage(running_jobs, specific_partitions)
    blocked = pending_counts_by_key([
        {**j, "blocked_by_quota": j.get("state_reason") in QUOTA_PENDING_REASONS}
        for j in pending_jobs
    ])

    # Which partitions actually appear in the queue, per account -- both
    # running and pending, so an idle-but-pending partition still gets a row.
    seen_partitions = {}
    for j in running_jobs + pending_jobs:
        seen_partitions.setdefault(j["account"], set()).add(j["partition"])

    out = []
    for (account, limit_partition), lim in limits.items():
        cpu_limit = lim.get("cpu")
        mem_limit = lim.get("mem_gb")
        if cpu_limit is None and mem_limit is None:
            continue

        if limit_partition is not None:
            # A partition with its own dedicated row: one row, as before.
            row_partitions = [limit_partition]
            shared_with = None
        else:
            # The account-wide pool: one row per partition that draws on it
            # (i.e. every partition seen for this account with no row of its
            # own), so epyc/batch/exfab each show their own usage rather
            # than one opaque combined number.
            dedicated = specific_partitions.get(account, set())
            row_partitions = sorted(
                p for p in seen_partitions.get(account, set()) if p not in dedicated
            ) or [None]
            shared_with = row_partitions

        for partition in row_partitions:
            u = usage.get((account, partition), {"cpu": 0, "mem_gb": 0.0, "job_count": 0})
            entry = {
                "account": account,
                "partition": partition,
                "cpu_used": u["cpu"],
                "cpu_limit": cpu_limit,
                "cpu_pct": round(100 * u["cpu"] / cpu_limit, 1) if cpu_limit else None,
                "mem_used_gb": round(u["mem_gb"], 1),
                "mem_limit_gb": round(mem_limit, 1) if mem_limit else None,
                "mem_pct": round(100 * u["mem_gb"] / mem_limit, 1) if mem_limit else None,
                "blocked_jobs": blocked.get((account, partition), 0),
                "shared_pool": shared_with,
            }
            out.append(entry)

    out.sort(key=lambda e: (e["cpu_pct"] if e["cpu_pct"] is not None else -1), reverse=True)
    return out
