"""Wrappers around squeue/sinfo/sacctmgr/sacct that always parse --json / -P
output rather than whitespace-delimited columns. Job names on this cluster
contain spaces and parentheses (e.g. "nf-RNASEQ_PREPARE_(Species_001)"),
which breaks column parsing silently.
"""
import glob
import json
import os
import shutil
import subprocess


class CollectError(RuntimeError):
    pass


# cron and other non-login invocations don't source /etc/profile.d, so PATH
# is a bare minimum (e.g. /usr/bin:/bin) and squeue/sinfo/sacctmgr aren't on
# it even though they work fine in an interactive shell. Locate SLURM's bin
# dir ourselves rather than requiring every crontab entry to hardcode a path
# that will go stale on the next SLURM version bump.
_SLURM_BIN_GLOBS = (
    "/opt/linux/rocky/*/x86_64/pkgs/slurm/*/bin",
    "/opt/*/slurm/*/bin",
)


def _ensure_slurm_on_path():
    if shutil.which("squeue"):
        return
    candidates = []
    for pattern in _SLURM_BIN_GLOBS:
        candidates.extend(glob.glob(pattern))
    for d in sorted(candidates, reverse=True):  # newest version first
        if os.path.exists(os.path.join(d, "squeue")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            return


def _run_json(cmd):
    _ensure_slurm_on_path()
    try:
        out = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30
        )
    except FileNotFoundError as e:
        raise CollectError(f"command not found: {cmd[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise CollectError(f"timed out: {' '.join(cmd)}") from e
    if out.returncode != 0:
        raise CollectError(f"{' '.join(cmd)} failed: {out.stderr.strip()}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as e:
        raise CollectError(f"bad JSON from {' '.join(cmd)}: {e}") from e


def get_squeue(user):
    """Returns the list of job dicts from `squeue --json -u user`."""
    data = _run_json(["squeue", "--json", "-u", user])
    return data.get("jobs", [])


def get_sinfo():
    """Returns the list of partition/node-state dicts from `sinfo --json`."""
    data = _run_json(["sinfo", "--json"])
    return data.get("sinfo", [])


_RSS_UNITS = {"": 1, "K": 1, "M": 1024, "G": 1024 * 1024, "T": 1024 * 1024 * 1024}


def _parse_rss_kb(val):
    """'15284404K' -> 15284404.0 (kilobytes). sacct/sstat RSS values are
    reported with a K/M/G/T suffix; bare numbers (rare, e.g. '0') are already KB."""
    val = (val or "").strip()
    if not val:
        return 0.0
    suffix = val[-1] if val and val[-1].isalpha() else ""
    num = val[:-1] if suffix else val
    try:
        return float(num) * _RSS_UNITS.get(suffix, 1)
    except ValueError:
        return 0.0


def get_running_memory_usage(running_job_ids):
    """Actual (not requested) peak memory per running job, via sstat MaxRSS.
    Returns {job_id_str: mem_used_gb}. sstat has no --json; -o --parsable2 is
    the only reliable machine-readable form. One batched call for all job IDs
    keeps this to ~2s even for 50+ jobs, vs one call per job.
    """
    if not running_job_ids:
        return {}
    _ensure_slurm_on_path()
    cmd = [
        "sstat", "-a", "-j", ",".join(running_job_ids),
        "-o", "JobID,MaxRSS", "--parsable2", "--noheader",
    ]
    try:
        out = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    if out.returncode != 0:
        return {}

    usage_kb = {}
    for line in out.stdout.splitlines():
        parts = line.split("|")
        if len(parts) < 2:
            continue
        step_id, rss_raw = parts[0], parts[1]
        job_id = step_id.split(".")[0]
        kb = _parse_rss_kb(rss_raw)
        if kb > usage_kb.get(job_id, 0):
            usage_kb[job_id] = kb
    return {jid: round(kb / (1024 * 1024), 2) for jid, kb in usage_kb.items()}


def get_assoc_limits(user):
    """Returns raw sacctmgr assoc rows as list of dicts:
    {account, partition, grp_tres, max_tres, grp_cpus, qos}
    partition is '' for the account-wide (cross-partition) row.
    """
    _ensure_slurm_on_path()
    cmd = [
        "sacctmgr", "-n", "-P", "show", "assoc",
        f"user={user}",
        "format=Account,Partition,GrpTRES,MaxTRES,GrpCPUs,QOS",
    ]
    try:
        out = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30
        )
    except FileNotFoundError as e:
        raise CollectError(f"command not found: {cmd[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise CollectError(f"timed out: {' '.join(cmd)}") from e
    if out.returncode != 0:
        raise CollectError(f"{' '.join(cmd)} failed: {out.stderr.strip()}")

    rows = []
    for line in out.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split("|")
        fields += [""] * (6 - len(fields))
        account, partition, grp_tres, max_tres, grp_cpus, qos = fields[:6]
        rows.append({
            "account": account,
            "partition": partition,
            "grp_tres": grp_tres,
            "max_tres": max_tres,
            "grp_cpus": grp_cpus,
            "qos": qos,
        })
    return rows
