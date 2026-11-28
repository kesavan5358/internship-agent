"""Operate the local Internship Agent API."""
import json
import shlex
import sys

import click

from cli_anything.internship_agent.core.operations import download, read_object
from cli_anything.internship_agent.utils.internship_agent_backend import Backend, BackendError
from cli_anything.internship_agent.utils.repl_skin import ReplSkin


class OutputGroup(click.Group):
    """Allow --json before or after any subcommand and serialize failures."""
    def main(self, args=None, **kwargs):
        args = list(sys.argv[1:] if args is None else args)
        json_mode = "--json" in args or bool((kwargs.get("obj") or {}).get("json"))
        if json_mode:
            args = ["--json"] + [arg for arg in args if arg != "--json"]
        try:
            return super().main(args, standalone_mode=False, **{k: v for k, v in kwargs.items() if k != "standalone_mode"})
        except (BackendError, click.ClickException) as error:
            if json_mode:
                click.echo(json.dumps({"error": str(error)}))
            else:
                click.echo(f"Error: {error}", err=True)
            raise SystemExit(getattr(error, "exit_code", 1))


@click.group(cls=OutputGroup, invoke_without_command=True)
@click.option("--url", envvar="INTERNSHIP_AGENT_URL", default="http://127.0.0.1:8000", show_default=True)
@click.option("--token-file", type=click.Path(path_type=str), help="Local data/.session_token override; never pass token contents.")
@click.option("--json", "json_mode", is_flag=True, help="Machine-readable results (also accepted after subcommands).")
@click.option("--dry-run", is_flag=True, help="Describe POST requests without sending or authenticating them.")
@click.pass_context
def cli(ctx, url, token_file, json_mode, dry_run):
    """Authenticated HTTP harness; no arguments enters the REPL."""
    if ctx.obj is None:
        backend = Backend(url, token_file, dry_run=dry_run)
        ctx.obj = {"backend": backend, "json": json_mode}
        ctx.call_on_close(backend.close)
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


def emit(ctx, value):
    click.echo(json.dumps(value, ensure_ascii=False, indent=None if ctx.obj["json"] else 2))


def call(ctx, method, path, **kwargs):
    emit(ctx, ctx.obj["backend"].request(method, path, **kwargs))


@cli.command()
@click.pass_context
def health(ctx):
    """Read public server health without requiring a token."""
    call(ctx, "GET", "/health")


@cli.group()
def jobs():
    """Inspect and add job records."""


@jobs.command("list")
@click.option("--company", default="")
@click.option("--location", default="")
@click.option("--role", default="")
@click.option("--status", default="")
@click.option("--min-score", type=click.FloatRange(0, 100), default=0)
@click.option("--include-filtered", is_flag=True)
@click.option("--offset", type=click.IntRange(min=0), default=0)
@click.option("--limit", type=click.IntRange(1, 200), default=50)
@click.pass_context
def jobs_list(ctx, **params):
    """List jobs with backend filters and pagination."""
    call(ctx, "GET", "/api/jobs", params=params)


@jobs.command("add")
@click.option("--input", "input_file", required=True, type=click.Path(exists=True, dir_okay=False))
@click.pass_context
def jobs_add(ctx, input_file):
    """Add a job from a JSON Intake object; backend validates fields."""
    call(ctx, "POST", "/api/jobs", body=read_object(input_file))


@cli.group(name="match")
def match_group():
    """Evaluate job matching."""


@match_group.command("evaluate")
@click.argument("job_id", type=click.IntRange(min=1))
@click.option("--explain", is_flag=True, help="Request AI explanation; may queue a task.")
@click.option("--settings", type=click.Path(exists=True, dir_okay=False), help="Matching settings JSON object.")
@click.pass_context
def evaluate(ctx, job_id, explain, settings):
    """Evaluate a job using backend matching logic."""
    call(ctx, "POST", f"/api/jobs/{job_id}/evaluate", body={"explain": explain, "settings": read_object(settings) if settings else {}})


@cli.group()
def docs():
    """Generate, inspect and download backend documents."""


@docs.command("generate")
@click.argument("job_id", type=click.IntRange(min=1))
@click.option("--kind", type=click.Choice(["cv", "cover_letter"]), required=True)
@click.pass_context
def generate(ctx, job_id, kind):
    """Generate a document; preserve queued task IDs in the result."""
    call(ctx, "POST", f"/api/jobs/{job_id}/documents", body={"kind": kind})


@docs.command("list")
@click.argument("job_id", type=click.IntRange(min=1))
@click.pass_context
def docs_list(ctx, job_id):
    """List a job's document versions."""
    call(ctx, "GET", f"/api/jobs/{job_id}/documents")


@docs.command("get")
@click.argument("document_id", type=click.IntRange(min=1))
@click.pass_context
def docs_get(ctx, document_id):
    """Get document metadata and review state."""
    call(ctx, "GET", f"/api/documents/{document_id}")


@docs.command("resume")
@click.argument("document_id", type=click.IntRange(min=1))
@click.pass_context
def docs_resume(ctx, document_id):
    """Resume a document after queued generation or fact-check tasks complete."""
    call(ctx, "POST", f"/api/documents/{document_id}/resume")


@docs.command("download")
@click.argument("document_id", type=click.IntRange(min=1))
@click.option("--format", type=click.Choice(["pdf", "docx"]), required=True)
@click.option("--output", required=True, type=click.Path(dir_okay=False))
@click.pass_context
def docs_download(ctx, document_id, format, output):
    """Download and verify a document without overwriting local files."""
    emit(ctx, download(ctx.obj["backend"], document_id, format, output))


@cli.group()
def tasks():
    """Inspect AI tasks and submit locally prepared outputs."""


@tasks.command("list")
@click.option("--status", default="pending", show_default=True)
@click.pass_context
def tasks_list(ctx, status):
    """List queued tasks including their output schema."""
    call(ctx, "GET", "/api/ai/tasks", params={"status": status})


@tasks.command("submit")
@click.argument("task_id", type=click.IntRange(min=1))
@click.option("--input", "input_file", required=True, type=click.Path(exists=True, dir_okay=False))
@click.pass_context
def submit(ctx, task_id, input_file):
    """Submit a JSON output object, wrapped as {output: object}."""
    call(ctx, "POST", f"/api/ai/tasks/{task_id}/submit", body={"output": read_object(input_file)})


@cli.command()
@click.pass_context
def sources(ctx):
    """List configured discovery sources."""
    call(ctx, "GET", "/api/discovery/sources")


@cli.command()
@click.option("--source", multiple=True, help="Configured source name; repeat to select several.")
@click.pass_context
def scan(ctx, source):
    """Scan configured sources; empty selection scans all sources."""
    call(ctx, "POST", "/api/discovery/scan", body={"sources": list(source)})


@cli.command()
@click.pass_context
def repl(ctx):
    """Run commands with shared connection settings; quit or exit to leave."""
    skin = ReplSkin("internship_agent", version="0.1.0")
    interactive = sys.stdin.isatty() and not ctx.obj["json"]
    if interactive:
        skin.print_banner()
    prompt_session = skin.create_prompt_session() if interactive else None
    while True:
        try:
            line = skin.get_input(prompt_session) if interactive else input()
        except (EOFError, KeyboardInterrupt):
            break
        if line.strip() in ("exit", "quit"):
            break
        if not line.strip():
            continue
        try:
            args = shlex.split(line)
            if args == ["help"]:
                args = ["--help"]
            if args and args[0] == "repl":
                raise BackendError("Already in the REPL.")
            cli.main(args, obj=ctx.obj)
        except (SystemExit, ValueError, BackendError) as error:
            if not isinstance(error, SystemExit):
                emit(ctx, {"error": str(error)})
    if interactive:
        skin.print_goodbye()


main = cli

if __name__ == "__main__":
    main()
