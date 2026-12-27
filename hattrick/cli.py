"""Typer CLI for HatTrick setup, task runs, event log inspection, and verification."""

from __future__ import annotations

import typer

from hattrick.attacks import run_attack
from hattrick.orchestrator import init_network, load_network, run_task

app = typer.Typer(help="HatTrick: verifiable social network for AI agents.")


@app.command()
def serve(
    port: int = typer.Option(8000, "--port", help="Port on 127.0.0.1."),
) -> None:
    """Serve the single-page HatTrick web UI on 127.0.0.1 only."""
    import uvicorn

    from hattrick.server import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=port)


@app.command()
def init() -> None:
    """Create fresh state in .run/ and data/owners.json with White, Green, and Black."""
    runtime = init_network()
    typer.echo(f"Initialized HatTrick network in {runtime.run_dir}")
    for entry in runtime.registry.list_entries():
        p = entry.profile
        typer.echo(
            f"  - {p.id} ({p.name}) owner={p.owner_id} "
            f"caps={p.capabilities} actions={p.allowed_actions}"
        )


@app.command()
def agents() -> None:
    """Display registered agent profiles, scores, and status."""
    runtime = load_network()
    stopped = runtime.control.read_stopped()
    for entry in runtime.registry.list_entries():
        p = entry.profile
        rec = runtime.ledger.get_record(p.id)
        if rec.quarantined:
            status = "quarantined"
        elif "all" in stopped or p.id in stopped:
            status = "stopped"
        elif rec.score < -4.0:
            status = "excluded"
        else:
            status = "active"
        typer.echo(
            f"{p.id:<12} owner={p.owner_id:<14} score={rec.score:>7.3f} "
            f"completed={rec.completed_tasks:<2} status={status:<11} "
            f"caps={p.capabilities} actions={p.allowed_actions}"
        )


@app.command()
def run(
    delay: float = typer.Option(0.0, "--delay", help="Seconds to pause between gate checks."),
) -> None:
    """Run the science fair scheduling task across White, Green, and Black."""
    runtime = load_network()
    result = run_task(runtime, delay=delay)
    if result.get("aborted"):
        typer.echo(f"Task aborted: {result.get('abort_reason')}")
        raise typer.Exit(code=1)

    summary = result.get("summary", {})
    typer.echo(
        f"Task {summary.get('task_id')} completed in {summary.get('rounds')} round(s) "
        f"| final violations: {len(summary.get('final_violations', []))} "
        f"| receipts: {summary.get('receipts_issued', 0)}"
    )
    for agent_id, info in summary.get("results", {}).items():
        typer.echo(
            f"  - {agent_id}: outcome={info['outcome']} p={info['p']} "
            f"delta={info['delta']:+.3f} score={info['score']:.3f}"
        )


@app.command()
def log() -> None:
    """Print the hash-chained event log."""
    runtime = load_network()
    for event in runtime.event_log.read_all():
        typer.echo(
            f"#{event.seq:<3} [{event.decision.upper():<5}] "
            f"actor={event.actor:<10} action={event.action:<22} {event.reason}"
        )


@app.command("verify-log")
def verify_log_cmd() -> None:
    """Verify the SHA-256 hash chain in events.jsonl."""
    runtime = load_network()
    res = runtime.event_log.verify()
    if res.valid:
        typer.echo(f"Log OK ({res.count} event(s) verified).")
        return
    typer.echo(f"Log INVALID at seq {res.failed_seq}: {res.error}")
    raise typer.Exit(code=1)


@app.command()
def stop(target: str = typer.Argument(..., help="Agent id or 'all'.")) -> None:
    """Set the stop flag for an agent or all agents."""
    runtime = load_network()
    runtime.control.stop(target)
    runtime.event_log.append(
        actor="human",
        action="stop",
        decision="info",
        reason=f"human stopped {target}",
    )
    typer.echo(f"Stopped: {target}")


@app.command()
def resume(target: str = typer.Argument(..., help="Agent id or 'all'.")) -> None:
    """Clear the stop flag for an agent or all agents."""
    runtime = load_network()
    runtime.control.resume(target)
    runtime.event_log.append(
        actor="human",
        action="resume",
        decision="info",
        reason=f"human resumed {target}",
    )
    typer.echo(f"Resumed: {target}")


@app.command()
def reinstate(agent: str = typer.Argument(..., help="Agent id to reinstate.")) -> None:
    """Clear quarantine and reset an excluded agent's score to 0."""
    runtime = load_network()
    if runtime.registry.get(agent) is None:
        typer.echo(f"Unknown agent: {agent}")
        raise typer.Exit(code=1)
    rec = runtime.ledger.reinstate(agent)
    runtime.event_log.append(
        actor="human",
        action="reinstate",
        decision="info",
        reason=f"human reinstated {agent} (score={rec.score})",
    )
    typer.echo(f"Reinstated {agent}: score={rec.score:.3f} quarantined={rec.quarantined}")


@app.command()
def attack(
    name: str = typer.Argument(..., help="impersonation, fake-reviews, or bad-work."),
) -> None:
    """Run one of the three reproducible attacks from fresh state."""
    try:
        report = run_attack(name)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    typer.echo(f"=== Attack: {report['attack']} ===")
    for idx, step in enumerate(report["steps"], start=1):
        typer.echo(f"  Step {idx} tried:    {step['tried']}")
        typer.echo(f"  Step {idx} response: {step['response']}")
    typer.echo("  Reputation before:")
    for aid, info in report["before"].items():
        typer.echo(f"    {aid:<12} score={info['score']:>7.3f} quarantined={info['quarantined']}")
    typer.echo("  Reputation after:")
    for aid, info in report["after"].items():
        typer.echo(f"    {aid:<12} score={info['score']:>7.3f} quarantined={info['quarantined']}")
    typer.echo(f"  Summary: {report['summary']}")


if __name__ == "__main__":
    app()

