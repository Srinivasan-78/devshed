"""Terminal, Markdown, and JSON ROI reporters."""

from __future__ import annotations

import json

from .models import RepoReport


def format_terminal(report: RepoReport) -> str:
    """Render a concise, readable terminal ROI summary."""
    lines: list[str] = [
        f"CI Cost Profiler & Auto-Optimizer — {report.target}",
        f"Workflows scanned: {report.workflows_scanned} | Findings: {len(report.findings)} "
        f"({report.auto_fixable_count} auto-fixable)",
        f"Estimated savings: ~{report.total_monthly_minutes_saved:.1f} min/mo "
        f"(~${report.total_monthly_dollars_saved:.2f}/mo) | "
        f"~{report.total_annual_hours_saved:.1f} hours/yr "
        f"(~${report.total_annual_dollars_saved:.2f}/yr, "
        f"~{report.total_annual_co2_kg_saved:.2f} kg CO2/yr)",
        "",
    ]

    if report.profile:
        p = report.profile
        lines.extend(
            [
                f"Observed spend ({p.days_analyzed}d, {p.total_runs} runs, wall-clock not billed minutes): "
                f"{p.total_minutes:.1f} min (~${p.total_estimated_usd:.2f})",
                f"Projected monthly spend: {p.monthly_projected_minutes:.1f} min/mo "
                f"(~${p.monthly_projected_usd:.2f}/mo) | "
                f"Superseded/cancelled waste: ~${p.wasted_superseded_usd:.2f}/mo",
                "",
            ]
        )

    if not report.findings:
        lines.append("No cost optimization issues found.")
        return "\n".join(lines)

    active_categories = [
        (cat, stats)
        for cat, stats in report.savings_by_category.items()
        if stats["findings_count"] > 0
    ]
    if active_categories:
        lines.append("Savings breakdown by category:")
        for cat, stats in active_categories:
            lines.append(
                f"  - {cat}: {stats['findings_count']} finding(s), "
                f"~${stats['monthly_dollars_saved']:.2f}/mo "
                f"(~${stats['annual_dollars_saved']:.2f}/yr, "
                f"~{stats['annual_hours_saved']:.1f} hours/yr)"
            )
        lines.append("")

    for idx, f in enumerate(report.findings, 1):
        loc = f"{f.workflow_file}" + (f" [{f.job_id}]" if f.job_id else "")
        lines.append(
            f"{idx}. [{f.severity.value.upper()}] {f.title} ({loc})\n"
            f"   Est. savings: ~{f.estimated_monthly_minutes_saved:.1f} min/mo "
            f"(~${f.estimated_monthly_dollars_saved:.2f}/mo)\n"
            f"   Fix: {f.fix_hint}"
        )
    return "\n".join(lines)


def format_markdown(report: RepoReport) -> str:
    """Render a Markdown PR comment / GitHub Step Summary ROI report."""
    lines: list[str] = [
        "## CI Cost Profiler & Auto-Optimizer Report",
        "",
        f"- **Workflows scanned:** {report.workflows_scanned}",
        f"- **Findings:** {len(report.findings)} ({report.auto_fixable_count} auto-fixable)",
        f"- **Estimated monthly savings:** **~${report.total_monthly_dollars_saved:.2f}/mo** "
        f"(~{report.total_monthly_minutes_saved:.1f} min/mo)",
        f"- **Estimated annual savings:** **~${report.total_annual_dollars_saved:.2f}/yr** "
        f"(~{report.total_annual_hours_saved:.1f} hours/yr, "
        f"~{report.total_annual_co2_kg_saved:.2f} kg CO2/yr)",
        "",
    ]

    if report.profile:
        p = report.profile
        lines.extend(
            [
                f"> **Observed Spend ({p.days_analyzed}d, wall-clock, not billed minutes):** {p.total_runs} runs, "
                f"{p.total_minutes:.1f} min (~${p.total_estimated_usd:.2f}; "
                f"projected **~${p.monthly_projected_usd:.2f}/mo**, "
                f"cancelled waste **~${p.wasted_superseded_usd:.2f}/mo**).",
                "",
            ]
        )

    if not report.findings:
        lines.append("All scanned workflows are optimized.")
        return "\n".join(lines)

    active_categories = [
        (cat, stats)
        for cat, stats in report.savings_by_category.items()
        if stats["findings_count"] > 0
    ]
    if active_categories:
        lines.extend(
            [
                "### Savings Breakdown by Category",
                "",
                "| Category | Findings | Monthly Savings | Annualized Savings |",
                "| --- | --- | --- | --- |",
            ]
        )
        for cat, stats in active_categories:
            lines.append(
                f"| `{cat}` | {stats['findings_count']} | "
                f"~${stats['monthly_dollars_saved']:.2f}/mo ({stats['monthly_minutes_saved']:.0f}m) | "
                f"~${stats['annual_dollars_saved']:.2f}/yr ({stats['annual_hours_saved']:.1f}h) |"
            )
        lines.append("")

    lines.extend(
        [
            "| Severity | Workflow | Job | Issue | Est. Savings/mo |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for f in report.findings:
        job = f"`{f.job_id}`" if f.job_id else "—"
        lines.append(
            f"| {f.severity.value.upper()} | `{f.workflow_file}` | {job} | "
            f"{f.title} | ~${f.estimated_monthly_dollars_saved:.2f} ({f.estimated_monthly_minutes_saved:.0f}m) |"
        )
    return "\n".join(lines)


def format_json(report: RepoReport) -> str:
    """Render a JSON ROI report."""
    return json.dumps(report.to_dict(), indent=2)
