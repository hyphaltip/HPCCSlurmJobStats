"""Group jobs by name prefix so a phone view shows workflows, not 400 rows.

'nf-RNASEQ_PREPARE_(Species_001)' -> 'nf-RNASEQ_PREPARE'
'nf-PREDICT' -> 'nf-PREDICT' (no parenthetical, used as-is)
'bash' -> 'bash'
"""
import re

_PAREN_SUFFIX = re.compile(r"_\([^)]*\)$")


def group_key(job_name):
    return _PAREN_SUFFIX.sub("", job_name) or job_name


def build_groups(jobs):
    """jobs: list of normalized job dicts (see publish.normalize_job).
    Returns a list of group dicts sorted by pending count descending, then
    running count descending.
    """
    groups = {}
    for j in jobs:
        key = group_key(j["name"])
        g = groups.setdefault(key, {
            "key": key,
            "running": 0,
            "pending": 0,
            "other": 0,
            "cpus_running": 0,
            "cpus_pending": 0,
            "mem_req_gb": 0.0,
            "mem_used_gb": 0.0,
            "jobs_with_usage": 0,
            "oldest_pending_s": 0,
            "longest_running_s": 0,
            "partitions": set(),
            "jobs": [],
        })
        state = j["state"]
        if state == "RUNNING":
            g["running"] += 1
            g["cpus_running"] += j["cpus"]
            g["mem_req_gb"] += j["mem_gb"]
            if j.get("mem_used_gb") is not None:
                g["mem_used_gb"] += j["mem_used_gb"]
                g["jobs_with_usage"] += 1
            g["longest_running_s"] = max(g["longest_running_s"], j.get("elapsed_s", 0))
        elif state == "PENDING":
            g["pending"] += 1
            g["cpus_pending"] += j["cpus"]
            g["mem_req_gb"] += j["mem_gb"]
            g["oldest_pending_s"] = max(g["oldest_pending_s"], j.get("pending_s", 0))
        else:
            g["other"] += 1
        g["partitions"].add(j["partition"])
        g["jobs"].append(j)

    out = []
    for g in groups.values():
        g["partitions"] = sorted(g["partitions"])
        g["mem_req_gb"] = round(g["mem_req_gb"], 1)
        g["mem_used_gb"] = round(g["mem_used_gb"], 1) if g["jobs_with_usage"] else None
        del g["jobs_with_usage"]
        out.append(g)

    out.sort(key=lambda g: (g["pending"], g["running"]), reverse=True)
    return out
