"""Compact ANSI terminal summary, meant to replace `sq` for daily use."""

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREEN = "\033[32m"
CYAN = "\033[36m"


def _color_for_pct(pct):
    if pct is None:
        return ""
    if pct >= 95:
        return RED
    if pct >= 80:
        return YELLOW
    return GREEN


def _bar(pct, width=20):
    pct = max(0, min(pct or 0, 100))
    filled = int(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def _hex_rgb(hex_color):
    hex_color = hex_color.lstrip("#")
    return tuple(int(hex_color[i:i + 2], 16) for i in (0, 2, 4))


def _badge(name, colors):
    """Wrap a partition name in a 24-bit ANSI background/foreground pair."""
    c = colors.get(name)
    if not c:
        return name
    r, g, b = _hex_rgb(c["bg"])
    fr, fg, fb = _hex_rgb(c["fg"])
    return f"\033[48;2;{r};{g};{b}m\033[38;2;{fr};{fg};{fb}m{name}{RESET}"


def _ljust_colored(plain, colored, width):
    """Pad a colored (escape-code-containing) string to `width` visible columns,
    using the plain text's length since escapes have zero display width."""
    return colored + " " * max(0, width - len(plain))


def _human_s(seconds):
    seconds = int(seconds)
    d, seconds = divmod(seconds, 86400)
    h, seconds = divmod(seconds, 3600)
    m, _ = divmod(seconds, 60)
    if d:
        return f"{d}d{h:02d}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"


def render(snapshot):
    colors = snapshot.get("partition_colors", {})
    lines = []
    lines.append(f"{BOLD}jobs · {snapshot['user']}@{snapshot['cluster']}{RESET}"
                  f"  {DIM}{snapshot['generated_at']}{RESET}")
    lines.append("")

    lines.append(f"{BOLD}QUOTAS{RESET}")
    shown_quotas = [q for q in snapshot["quotas"] if q["cpu_limit"] is not None]
    acct_width = max((len(f"account={q['account']}") for q in shown_quotas), default=0)
    part_width = max((len(q["partition"]) for q in shown_quotas if q["partition"]), default=0)
    for q in shown_quotas:
        acct_col = f"account={q['account']}".ljust(acct_width)
        if q["partition"]:
            part_col = _ljust_colored(q["partition"], _badge(q["partition"], colors), part_width)
        else:
            part_col = " " * part_width
        color = _color_for_pct(q["cpu_pct"])
        bar = _bar(q["cpu_pct"])
        blocked = f"  {RED}{q['blocked_jobs']} blocked{RESET}" if q["blocked_jobs"] else ""
        pool = q.get("shared_pool")
        shared = f"  {DIM}(shared w/ {','.join(_badge(p, colors) for p in pool if p != q['partition'])}){RESET}" \
            if pool and len(pool) > 1 else ""
        lines.append(
            f"  {acct_col}  {part_col} {color}{bar}{RESET} "
            f"{q['cpu_used']:>4}/{q['cpu_limit']:<4} cpus ({q['cpu_pct']:>5.1f}%){blocked}{shared}"
        )
    lines.append("")

    t = snapshot["totals"]
    mem_used = t.get("mem_used_gb_running")
    mem_str = f"{mem_used:.0f}/{t['mem_gb_running']:.0f} GB used/req" if mem_used is not None \
        else f"{t['mem_gb_running']:.0f} GB req"
    lines.append(
        f"{BOLD}TOTALS{RESET}  "
        f"{GREEN}{t['running']} running{RESET}  "
        f"{YELLOW}{t['pending']} pending{RESET}  "
        f"{t['cpus_running']} cpus  {mem_str}"
    )
    lines.append("")

    if snapshot["pending_reasons"]:
        lines.append(f"{BOLD}PENDING REASONS{RESET}")
        for reason, count in sorted(snapshot["pending_reasons"].items(),
                                     key=lambda kv: kv[1], reverse=True):
            lines.append(f"  {count:>4}  {reason}")
        lines.append("")

    lines.append(f"{BOLD}WORKFLOWS{RESET}")
    for g in snapshot["groups"][:15]:
        parts = ",".join(_badge(p, colors) for p in g["partitions"])
        mem_used = g.get("mem_used_gb")
        mem_str = f"{mem_used:.0f}/{g['mem_req_gb']:.0f}G" if mem_used is not None \
            else f"{g['mem_req_gb']:.0f}G req"
        cpus_running = g.get("cpus_running", 0)
        cpus_pending = g.get("cpus_pending", 0)
        cpu_str = f"{cpus_running}cpu" + (f"+{cpus_pending}pend" if cpus_pending else "")
        lines.append(
            f"  {g['key']:<28} {GREEN}{g['running']:>3} run{RESET} "
            f"{YELLOW}{g['pending']:>4} pend{RESET}  {cpu_str:<14} {mem_str:<12} [{parts}]"
        )
    lines.append("")

    if snapshot.get("memory_by_partition"):
        lines.append(f"{BOLD}MEMORY BY PARTITION{RESET}")
        max_req = max((p["mem_req_gb"] for p in snapshot["memory_by_partition"]), default=1) or 1
        for p in snapshot["memory_by_partition"]:
            used = p.get("mem_used_gb")
            req = p["mem_req_gb"]
            pct_of_req = round(100 * used / req, 1) if used is not None and req else None
            fill_pct = 100 * (used if used is not None else req) / max_req
            color = _color_for_pct(pct_of_req) if pct_of_req is not None else CYAN
            bar = _bar(fill_pct)
            label = used is not None and f"{used:>6.0f} / {req:<6.0f} GB used/req" or f"{req:>6.0f} GB req"
            badge = _ljust_colored(p["partition"], _badge(p["partition"], colors), 14)
            lines.append(f"  {badge} {color}{bar}{RESET} {label}")
        lines.append("")

    near_wall = [j for j in snapshot["running_jobs"]
                 if (j.get("pct_walltime") or 0) >= 80]
    if near_wall:
        lines.append(f"{BOLD}{RED}NEAR WALLTIME{RESET}")
        for j in near_wall[:10]:
            mem_used = j.get("mem_used_gb")
            mem_str = f"{mem_used:.0f}/{j['mem_gb']:.0f}G" if mem_used is not None else f"{j['mem_gb']:.0f}G req"
            badge = _ljust_colored(j["partition"], _badge(j["partition"], colors), 10)
            lines.append(
                f"  {badge} {j['id']:<12} {j['name']:<24} {j['pct_walltime']:>5.1f}%  "
                f"elapsed {_human_s(j['elapsed_s'])}  {mem_str}"
            )
        lines.append("")

    return "\n".join(lines)
