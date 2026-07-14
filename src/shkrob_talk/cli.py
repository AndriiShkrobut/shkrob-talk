import fcntl
import logging
import os
import subprocess
import sys

import click

from shkrob_talk.config import Config, load_config, save_default_config
from shkrob_talk.ipc import is_daemon_running, send_command
from shkrob_talk.platform import detect_platform, check_dependencies


def _setup_logging(verbose: bool):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _acquire_toggle_lock(config: Config) -> int | None:
    """Try to grab an exclusive lock. Returns fd on success, None if locked."""
    config.runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_path = config.runtime_dir / "toggle.lock"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_WRONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        return None


@click.group(invoke_without_command=True)
@click.option("-v", "--verbose", is_flag=True, help="Enable debug logging")
@click.pass_context
def main(ctx, verbose):
    """shkrob-talk — Local speech-to-text dictation tool."""
    _setup_logging(verbose)
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@main.command()
@click.option("-d", "--daemonize", is_flag=True, help="Run in background")
@click.pass_context
def start(ctx, daemonize):
    """Start the shkrob-talk daemon."""
    config = load_config()

    if is_daemon_running(config.socket_path):
        click.echo("Daemon is already running.")
        return

    from shkrob_talk.models import is_model_downloaded
    if not is_model_downloaded(config):
        click.echo("Model not downloaded. Run 'shkrob-talk setup' first.")
        sys.exit(1)

    if daemonize:
        # macOS: use subprocess.Popen instead of fork to avoid
        # Objective-C runtime crash when Apple frameworks are loaded.
        if sys.platform == "darwin":
            _start_daemon_background(config)
            click.echo("Daemon started")
            return
        pid = os.fork()
        if pid > 0:
            click.echo(f"Daemon started (PID {pid})")
            return
        os.setsid()
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        os.close(devnull)

    from shkrob_talk.daemon import Daemon
    daemon = Daemon(config)
    daemon.run()


@main.command()
def toggle():
    """Toggle recording on/off. Starts daemon if not running."""
    config = load_config()

    # Prevent concurrent toggle invocations (key repeat protection)
    lock_fd = _acquire_toggle_lock(config)
    if lock_fd is None:
        sys.exit(0)

    try:
        if not is_daemon_running(config.socket_path):
            _start_daemon_background(config)

            import time
            for _ in range(50):
                time.sleep(0.1)
                if is_daemon_running(config.socket_path):
                    break
            else:
                sys.exit(1)

        resp = send_command(config.socket_path, "toggle")
        if "error" not in resp:
            click.echo(resp.get("status", "ok"))
    finally:
        os.close(lock_fd)


@main.command()
def cancel():
    """Cancel recording without transcribing."""
    config = load_config()
    resp = send_command(config.socket_path, "cancel")
    if "error" in resp:
        click.echo(f"Error: {resp['error']}", err=True)
        sys.exit(1)
    click.echo(resp.get("status", "ok"))


@main.command()
def stop():
    """Stop the daemon."""
    config = load_config()
    resp = send_command(config.socket_path, "stop")
    if "error" in resp:
        click.echo(f"Error: {resp['error']}", err=True)
        sys.exit(1)
    click.echo("Daemon stopping")


@main.command()
def status():
    """Show daemon status."""
    config = load_config()
    resp = send_command(config.socket_path, "status")
    if "error" in resp:
        click.echo(f"Daemon: not running ({resp['error']})")
        return
    click.echo(f"Daemon: running")
    click.echo(f"  State: {resp.get('state', '?')}")
    click.echo(f"  Model: {resp.get('model', '?')}")
    segs = resp.get("text_segments", 0)
    if segs:
        click.echo(f"  Segments: {segs}")


@main.command()
@click.option("--force", is_flag=True, help="Re-download even if already present")
def setup(force):
    """Download model and check system dependencies."""
    config = load_config()

    click.echo("Checking system dependencies...")
    platform = detect_platform()
    deps = check_dependencies()

    all_ok = True
    for name, found in deps.items():
        dep_status = click.style("OK", fg="green") if found else click.style("MISSING", fg="red")
        click.echo(f"  {name}: {dep_status}")
        if not found:
            all_ok = False

    if not all_ok:
        click.echo()
        if platform.session.value == "wayland":
            click.echo("Install missing deps:")
            if not deps.get("wl-copy"):
                click.echo("  sudo apt install wl-clipboard")
            if not deps.get("paste tool (ydotool)"):
                click.echo("  sudo apt install ydotool")
                click.echo("  sudo usermod -aG input $USER")
                click.echo("  (log out and back in after adding the group)")
        else:
            click.echo("Install missing deps: sudo apt install xclip xdotool")

    click.echo()
    click.echo("Checking Python dependencies...")
    py_deps = {"sherpa_onnx": "sherpa-onnx", "sounddevice": "sounddevice", "PySide6.QtWidgets": "PySide6"}
    for module, pkg in py_deps.items():
        try:
            __import__(module)
            click.echo(f"  {pkg}: {click.style('OK', fg='green')}")
        except (ImportError, OSError) as e:
            click.echo(f"  {pkg}: {click.style('MISSING', fg='red')}")
            if "portaudio" in str(e).lower():
                click.echo(f"    sudo apt install libportaudio2 && pip install {pkg}")
            else:
                click.echo(f"    pip install {pkg}")

    click.echo()
    from shkrob_talk.models import download_model
    download_model(config, force=force)

    if not config.config_file.exists():
        path = save_default_config()
        click.echo(f"\nConfig created: {path}")
    else:
        click.echo(f"\nConfig: {config.config_file}")

    click.echo()
    click.echo(click.style("Setup complete!", fg="green"))
    click.echo()
    click.echo("Quick start:")
    click.echo("  1. Run: shkrob-talk start")
    click.echo("  2. In another terminal: shkrob-talk toggle")
    click.echo("  3. Speak, then: shkrob-talk toggle")
    click.echo()
    click.echo("For hands-free use, bind a system shortcut to: shkrob-talk toggle")


@main.group(invoke_without_command=True)
@click.pass_context
def config(ctx):
    """View or edit configuration."""
    if ctx.invoked_subcommand is None:
        cfg = load_config()
        if cfg.config_file.exists():
            click.echo(cfg.config_file.read_text())
        else:
            click.echo(f"No config file. Create one with: shkrob-talk setup")
            click.echo(f"Expected at: {cfg.config_file}")


@config.command("set")
@click.argument("key")
@click.argument("value")
def config_set(key, value):
    """Set a config value (e.g., 'behavior.auto_paste false')."""
    from shkrob_talk.config import SECTIONS
    from dataclasses import fields as dc_fields

    cfg = load_config()
    if not cfg.config_file.exists():
        save_default_config(cfg.config_file)

    content = cfg.config_file.read_text()

    parts = key.split(".")
    if len(parts) != 2:
        click.echo("Key format: section.key (e.g., behavior.auto_paste)", err=True)
        sys.exit(1)

    section, param = parts

    if section not in SECTIONS:
        click.echo(f"Unknown section: [{section}]. Available: {', '.join(SECTIONS.keys())}", err=True)
        sys.exit(1)

    valid_keys = [f.name for f in dc_fields(SECTIONS[section])]
    if param not in valid_keys:
        click.echo(f"Unknown key: {param}. Available in [{section}]: {', '.join(valid_keys)}", err=True)
        sys.exit(1)

    if value.lower() in ("true", "false"):
        formatted = value.lower()
    else:
        try:
            float(value)
            formatted = value
        except ValueError:
            formatted = f'"{value}"'

    lines = content.split("\n")
    in_section = False
    found = False
    insert_at = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(f"[{section}]"):
            in_section = True
            insert_at = i
        elif stripped.startswith("[") and in_section:
            break
        elif in_section:
            insert_at = i
            if stripped.startswith(f"{param}"):
                lines[i] = f"{param} = {formatted}"
                found = True
                break

    if not found and insert_at is not None:
        lines.insert(insert_at + 1, f"{param} = {formatted}")
        found = True

    if not found:
        click.echo(f"Section not found: [{section}]", err=True)
        sys.exit(1)

    cfg.config_file.write_text("\n".join(lines))
    click.echo(f"Set {key} = {value}")


@config.command("edit")
def config_edit():
    """Open config in $EDITOR."""
    cfg = load_config()
    if not cfg.config_file.exists():
        save_default_config(cfg.config_file)
    editor = os.environ.get("EDITOR", "nano")
    os.execlp(editor, editor, str(cfg.config_file))


def _start_daemon_background(config: Config):
    """Start the daemon as a background process."""
    if is_daemon_running(config.socket_path):
        return
    subprocess.Popen(
        [sys.executable, "-m", "shkrob_talk", "start"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
