"""Regression test for the quota-matching logic, using a frozen squeue/sacctmgr
capture (tests/fixtures/) taken while the stajichlab account-wide CPU pool was
saturated (100%) and 343 jobs were pending on AssocGrpCpuLimit.

Two hard cases this locks in:

1. An association row can exist for a partition (e.g. stajichlab|stajichlab)
   with *no* GrpTRES cap, and jobs on that partition must still be excluded
   from the account-wide blank-partition bucket -- an earlier version of this
   code silently let them leak in and reported the account-wide pool at
   137.5% instead of the true, SLURM-enforced 100%.

2. The account-wide pool is shared by several partitions at once (epyc,
   batch, exfab here) that have no dedicated row of their own. Each must get
   its own quota row showing its own usage against the shared limit, rather
   than being collapsed into one row that only says "stajichlab" and hides
   which partition the capacity actually went to.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobprogress import publish  # noqa: E402

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def _load_assoc_rows():
    rows = []
    with open(os.path.join(FIXTURE_DIR, "sacctmgr_assoc.txt")) as f:
        for line in f:
            if not line.strip():
                continue
            fields = line.rstrip("\n").split("|")
            fields += [""] * (6 - len(fields))
            account, partition, grp_tres, max_tres, grp_cpus, qos = fields[:6]
            rows.append({
                "account": account, "partition": partition,
                "grp_tres": grp_tres, "max_tres": max_tres,
                "grp_cpus": grp_cpus, "qos": qos,
            })
    return rows


def _load_snapshot():
    raw_jobs = json.load(open(os.path.join(FIXTURE_DIR, "squeue.json")))["jobs"]
    sinfo_rows = json.load(open(os.path.join(FIXTURE_DIR, "sinfo.json")))["sinfo"]
    assoc_rows = _load_assoc_rows()
    return publish.build_snapshot("testuser", "hpcc", raw_jobs, assoc_rows,
                                   sinfo_rows, now=1784897000)


def test_shared_pool_broken_out_by_partition():
    snap = _load_snapshot()
    quotas = {(q["account"], q["partition"]): q for q in snap["quotas"]}

    # epyc, batch, exfab share the account-wide 384-cpu pool and must each
    # appear as their own row (not collapsed into one "stajichlab" row),
    # each carrying the shared 384 limit but their own usage.
    epyc = quotas[("stajichlab", "epyc")]
    batch = quotas[("stajichlab", "batch")]
    exfab = quotas[("stajichlab", "exfab")]
    assert epyc["cpu_limit"] == batch["cpu_limit"] == exfab["cpu_limit"] == 384
    assert epyc["cpu_used"] == 380
    assert batch["cpu_used"] == 2
    assert exfab["cpu_used"] == 2
    # combined they equal the true SLURM-enforced ceiling for the pool
    assert epyc["cpu_used"] + batch["cpu_used"] + exfab["cpu_used"] == 384
    assert epyc["shared_pool"] == ["batch", "epyc", "exfab"]

    # the plain account-wide row (partition=None) is gone -- everything
    # sharing the pool now has its own partition-labeled row instead
    assert ("stajichlab", None) not in quotas

    # dedicated per-partition rows are unaffected, and NOT part of the pool
    highclock = quotas[("stajichlab", "highclock")]
    assert highclock["cpu_limit"] == 32
    assert highclock["cpu_used"] == 32
    assert highclock["shared_pool"] is None


def test_uncapped_dedicated_partition_produces_no_quota_row():
    snap = _load_snapshot()
    keys = {(q["account"], q["partition"]) for q in snap["quotas"]}
    # stajichlab|stajichlab has no GrpTRES -- unlimited, so it must not
    # appear as a quota row at all (there is nothing to meter).
    assert ("stajichlab", "stajichlab") not in keys


def test_totals_match_raw_job_counts():
    snap = _load_snapshot()
    assert snap["totals"]["running"] == 55
    assert snap["totals"]["pending"] == 347


def test_job_names_with_parens_and_spaces_round_trip():
    snap = _load_snapshot()
    names = {j["name"] for g in snap["groups"] for j in g["jobs"]}
    assert any("(" in n for n in names)


if __name__ == "__main__":
    test_shared_pool_broken_out_by_partition()
    test_uncapped_dedicated_partition_produces_no_quota_row()
    test_totals_match_raw_job_counts()
    test_job_names_with_parens_and_spaces_round_trip()
    print("all tests passed")
