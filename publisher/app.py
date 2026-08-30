"""Typer CLI entrypoint. Run with: python -m publisher.app <command> [args]"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import typer
from dotenv import load_dotenv
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from publisher import selectors
from publisher.config import Settings
from publisher.content_generator import generate_article_markdown, write_generated_article
from publisher.history import HistoryStore
from publisher.logger import console, get_logger, setup_logging
from publisher.login import SessionExpiredError, interactive_login
from publisher.markdown_parser import MarkdownParseError, parse_article
from publisher.medium import MediumPublisher
from publisher.models import Article, PublishMode, PublishStatus
from publisher.scheduler import parse_target_datetime, run_scheduled
from publisher.url_importer import import_from_url
from publisher.utils import human_pause, slugify

load_dotenv()

app = typer.Typer(help="Publish Markdown articles to Medium via browser automation.")
logger = get_logger("app")


def _load_settings(headless: bool | None = None) -> Settings:
    overrides: dict[str, Any] = {}
    if headless is not None:
        overrides["browser"] = {"headless": headless}
    settings = Settings.load(**overrides)
    setup_logging(settings.paths.logs_dir, settings.log_level, settings.logging)
    return settings


def _parse_or_exit(path: Path) -> Article:
    """Parse an article, turning a parse failure into a clear message instead of a
    raw traceback -- the file is on disk either way, so the user can go fix it."""
    try:
        return parse_article(path)
    except (MarkdownParseError, OSError) as exc:
        console.print(f"[red]Could not read {path}:[/red] {exc}")
        raise typer.Exit(code=1) from exc


def _execute_article(
    publisher: MediumPublisher,
    history: HistoryStore,
    path: Path,
    article: Article,
    mode: PublishMode,
) -> str:
    """Run one article through publish/draft. Captures failure artifacts and records
    the outcome in history either way, so bulk-publish can isolate per-article failures."""
    slug = slugify(article.title)
    try:
        if mode is PublishMode.PUBLISH:
            url = publisher.publish_article(article)
        else:
            url = publisher.save_draft(article)
    except Exception as exc:
        screenshot, html = publisher.capture_failure_artifacts(slug)
        logger.exception("Run failed for %s", path)
        history.record_attempt(
            str(path), article.content_hash, mode.value, PublishStatus.FAILED.value,
            error_message=str(exc),
        )
        console.print(
            f"[red]Failed:[/red] {path} -- {exc}\n  screenshot: {screenshot}\n  html: {html}"
        )
        raise

    status = PublishStatus.PUBLISHED if mode is PublishMode.PUBLISH else PublishStatus.DRAFT
    history.record_attempt(
        str(path), article.content_hash, mode.value, status.value, medium_url=url
    )
    return url


def _publish_or_draft(
    path: Path,
    mode: PublishMode,
    force: bool,
    headless: bool | None,
    settings: Settings | None = None,
) -> None:
    settings = settings or _load_settings(headless=headless)
    article = _parse_or_exit(path)

    with HistoryStore(settings.paths.history_db_path) as history:
        if history.should_skip(str(path), article.content_hash, mode.value, force):
            console.print(
                f"[yellow]Skipping {path} -- unchanged content already {mode.value}ed. "
                f"Use --force to override.[/yellow]"
            )
            return

        with MediumPublisher(settings, headless=headless) as publisher:
            try:
                url = _execute_article(publisher, history, path, article, mode)
            except Exception as exc:
                raise typer.Exit(code=1) from exc

    console.print(f"[green]Done.[/green] {mode.value.capitalize()}ed: {url}")


@app.command()
def login(
    headless: bool = typer.Option(False, help="Run the login browser headless (not recommended)."),
) -> None:
    """Open a browser to log in to Medium manually; persists the session for reuse."""
    settings = _load_settings(headless=headless)
    console.print("Opening Medium...")
    try:
        interactive_login(settings)
    except SessionExpiredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print("[green]Login successful. Session saved.[/green]")


@app.command()
def publish(
    path: Path,
    force: bool = typer.Option(False, help="Reprocess even if this exact content was already published."),
    headless: Optional[bool] = typer.Option(None, help="Override the configured headless setting."),
) -> None:
    """Publish a Markdown article to Medium."""
    _publish_or_draft(path, mode=PublishMode.PUBLISH, force=force, headless=headless)


@app.command()
def draft(
    path: Path,
    force: bool = typer.Option(False, help="Reprocess even if this exact content was already drafted."),
    headless: Optional[bool] = typer.Option(None, help="Override the configured headless setting."),
) -> None:
    """Save a Markdown article as a Medium draft."""
    _publish_or_draft(path, mode=PublishMode.DRAFT, force=force, headless=headless)


@app.command()
def test(
    headless: Optional[bool] = typer.Option(None, help="Override the configured headless setting."),
) -> None:
    """Validate the session and resolve every pre-editor selector group, without posting."""
    settings = _load_settings(headless=headless)
    table = Table(title="Selector / session check")
    table.add_column("Check")
    table.add_column("Result")

    try:
        with MediumPublisher(settings, headless=headless) as publisher:
            assert publisher.page is not None
            try:
                publisher.ensure_session_valid()
                table.add_row("Session valid", "[green]OK[/green]")
            except SessionExpiredError as exc:
                table.add_row("Session valid", f"[red]FAIL[/red] ({exc})")
                console.print(table)
                raise typer.Exit(code=1) from exc

            for group in (selectors.SESSION_AVATAR, selectors.NEW_STORY_BUTTON):
                try:
                    selectors.resolve(publisher.page, group, timeout=settings.timeouts.element_ms)
                    table.add_row(group.name, "[green]OK[/green]")
                except selectors.SelectorResolutionError as exc:
                    table.add_row(group.name, f"[red]FAIL[/red] ({exc})")
    except SessionExpiredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(table)


@app.command("bulk-publish")
def bulk_publish(
    folder: Path,
    mode: PublishMode = typer.Option(PublishMode.PUBLISH, help="Publish or save as a draft."),
    force: bool = typer.Option(False, help="Reprocess every article, ignoring history."),
    headless: Optional[bool] = typer.Option(None, help="Override the configured headless setting."),
) -> None:
    """Publish or draft every .md article under a folder; resumable and deduplicated."""
    settings = _load_settings(headless=headless)
    md_paths = sorted(folder.rglob("*.md"))
    if not md_paths:
        console.print(f"[yellow]No .md files found under {folder}[/yellow]")
        return

    articles: list[tuple[Path, Article]] = []
    unparseable: list[Path] = []
    for md_path in md_paths:
        try:
            articles.append((md_path, parse_article(md_path)))
        except Exception as exc:  # noqa: BLE001 - one bad article shouldn't abort the scan
            logger.error("Skipping %s -- failed to parse: %s", md_path, exc)
            unparseable.append(md_path)

    if unparseable:
        console.print(
            f"[yellow]{len(unparseable)} file(s) could not be parsed and were skipped:[/yellow] "
            + ", ".join(str(p) for p in unparseable)
        )

    with HistoryStore(settings.paths.history_db_path) as history:
        discovered = [(p, a.content_hash) for p, a in articles]
        pending_paths = {str(p) for p in history.pending_for_bulk(discovered, mode.value, force)}
        to_run = [(p, a) for p, a in articles if str(p) in pending_paths]

        if not to_run:
            console.print(
                "[yellow]Nothing to do -- everything already up to date. Use --force to reprocess.[/yellow]"
            )
            return

        console.print(f"Processing {len(to_run)}/{len(articles)} article(s)...")
        succeeded = 0
        failed = 0

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
        ) as progress:
            description = "Publishing" if mode is PublishMode.PUBLISH else "Drafting"
            task_id = progress.add_task(description, total=len(to_run))
            with MediumPublisher(settings, headless=headless) as publisher:
                for index, (path, article) in enumerate(to_run, start=1):
                    progress.update(task_id, description=path.name)
                    try:
                        _execute_article(publisher, history, path, article, mode)
                        succeeded += 1
                    except Exception:  # noqa: BLE001 - already logged/recorded; keep the batch going
                        failed += 1
                    progress.advance(task_id)
                    if index < len(to_run):
                        human_pause(settings.pacing.article_pause_s)

        console.print(f"[green]{succeeded} succeeded[/green], [red]{failed} failed[/red] out of {len(to_run)}.")


@app.command()
def generate(
    topic: str,
    tags: str = typer.Option("", help="Comma-separated tags, up to 5."),
    model: Optional[str] = typer.Option(
        None, help="OpenAI model to use. Defaults to the configured generation.model."
    ),
    mode: PublishMode = typer.Option(PublishMode.PUBLISH, help="Publish or save as a draft."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
) -> None:
    """Generate an article from a topic with OpenAI, then publish (or draft) it."""
    settings = _load_settings()
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]

    generation = settings.generation.model_copy(update={"model": model} if model else {})
    console.print(f"Generating article about {topic!r} with {generation.model}...")
    try:
        markdown_text = generate_article_markdown(topic, tags=tag_list, settings=generation)
    except Exception as exc:  # noqa: BLE001 - surface the OpenAI client's own error message
        console.print(f"[red]Generation failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    article_path = write_generated_article(markdown_text, settings.paths.articles_dir)
    article = _parse_or_exit(article_path)
    console.print(f"[green]Generated:[/green] {article_path}")
    console.print(f"Title: {article.title}")
    if article.subtitle:
        console.print(f"Subtitle: {article.subtitle}")

    verb = mode.value
    if not yes and not typer.confirm(f"{verb.capitalize()} {article.title!r} to Medium now?", default=False):
        console.print(f"[yellow]Not {verb}ed. The generated file is saved at {article_path}.[/yellow]")
        return

    _publish_or_draft(article_path, mode=mode, force=False, headless=None, settings=settings)


@app.command()
def schedule(
    path: Path,
    at: str = typer.Option(..., "--at", help="Target time: 'YYYY-MM-DD HH:MM' or ISO 8601."),
    mode: PublishMode = typer.Option(PublishMode.PUBLISH, help="Publish or save as a draft."),
) -> None:
    """Block until the given time, then publish or draft the article."""
    try:
        target = parse_target_datetime(at)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    console.print(f"Scheduled to {mode.value} {path} at {target.isoformat()}.")
    run_scheduled(target, lambda: _publish_or_draft(path, mode=mode, force=False, headless=None))


@app.command("import-url")
def import_url_cmd(
    url: str,
    publish_after: bool = typer.Option(False, "--publish", help="Publish immediately after import."),
    draft_after: bool = typer.Option(False, "--draft", help="Save as a draft immediately after import."),
) -> None:
    """Import an article from a URL as local Markdown, optionally publishing/drafting it."""
    if publish_after and draft_after:
        raise typer.BadParameter("Pass at most one of --publish / --draft.")

    settings = _load_settings()
    article_path = import_from_url(url, settings.paths.articles_dir, settings.importing)
    console.print(f"[green]Imported:[/green] {article_path}")

    if publish_after:
        _publish_or_draft(
            article_path, PublishMode.PUBLISH, force=False, headless=None, settings=settings
        )
    elif draft_after:
        _publish_or_draft(
            article_path, PublishMode.DRAFT, force=False, headless=None, settings=settings
        )


@app.command()
def history(
    limit: int = typer.Option(20, help="Maximum number of rows to show."),
    status: Optional[PublishStatus] = typer.Option(None, help="Filter by status."),
) -> None:
    """Show recent publish/draft attempts."""
    settings = _load_settings()
    table = Table(title="Publish history")
    for column in ("ID", "Article", "Mode", "Status", "URL", "Updated"):
        table.add_column(column)

    style_by_status = {"published": "green", "draft": "yellow", "failed": "red"}
    with HistoryStore(settings.paths.history_db_path) as store:
        for record in store.list_recent(limit=limit, status=status.value if status else None):
            style = style_by_status[record.status.value]
            table.add_row(
                str(record.id),
                record.article_path,
                record.mode.value,
                f"[{style}]{record.status.value}[/{style}]",
                record.medium_url or "-",
                record.updated_at.isoformat(),
            )
    console.print(table)


if __name__ == "__main__":
    app()
