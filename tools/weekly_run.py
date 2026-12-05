#!/usr/bin/env python3
"""Run the pipeline once and report what happened.

Usage:
    python3 tools/weekly_run.py [--root PROJECT_ROOT] [--keep-snapshots]

The script is the mechanical part of the weekly cron job:

1. snapshot the generated ``rss/`` tree so we can tell what the feeds changed;
2. run ``start.sh`` and capture every log line;
3. work out which stage failed and why — an expired cookie or a network hiccup
   is expected and must not be "fixed", a traceback in our own code is a bug
   worth fixing;
4. snapshot ``rss/`` again and diff the two.

It prints a machine readable summary (last lines are JSON) so the agent that
runs this can act on the result and then notify the user.

Attribution is per stage.  ``start.sh`` prints ``===> stage: <name>`` before
each stage and a ``===> stage summary: name=code ...`` line at the end, so the
log can be split back into stages.  Only a *failing* stage is classified:
during a healthy run yt-dlp still logs ``HTTP Error 567`` warnings that the
playurl fallback then recovers from, and reporting those as "network problems"
every single week would be noise, not signal.

Two subtleties that a naive stage-only view would miss:

* The RSS tree does not necessarily live on this disk.  Since the pipeline
  moved to object storage (commit c7d4a44) the local ``output/`` directory is
  gone, so a local-only snapshot would compare two empty directories and
  report "no changes" every single week.  The snapshot therefore follows the
  configured storage backend.
* A stage can exit 0 while individual episodes failed — by design, one broken
  video must not stop the whole round.  The stage summary then stays green and
  the dropped episodes go unnoticed, so task-level failures are collected
  from our own logger's ERROR lines as well.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

HERE = Path(__file__).resolve().parent
DIFF_TOOL = HERE / "rss_diff.py"

# ``tools/`` is not a package and is absent from ``sys.path`` when this file is
# loaded by path (the test suite uses ``importlib.util.spec_from_file_location``),
# so make the sibling module importable before reaching for it.
try:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from weekly_diagnose import (
        _classify,
        _dependency_issues,
        _split_stages,
        _stage_codes,
        _task_failures,
        _verdict,
    )
except ImportError as exc:
    # ``ImportError`` covers three different failures and naming the wrong one
    # sends the reader hunting in the wrong file.  Only ``ModuleNotFoundError``
    # whose ``name`` is the sibling itself means "not there"; a plain
    # ``ImportError`` (``cannot import name '_classify'``) and a
    # ``ModuleNotFoundError`` for anything else both mean the file is present
    # but something about it is broken.
    if isinstance(exc, ModuleNotFoundError) and exc.name == "weekly_diagnose":
        raise SystemExit(f"weekly_diagnose.py is missing next to weekly_run.py: {exc}") from exc
    raise SystemExit(f"weekly_diagnose.py could not be loaded: {exc}") from exc


class _ResolveRoot(Protocol):
    """Mirror of ``bilibili_podcast.store.resolve_root`` — the import below can
    fail, and a bare ``Callable[...]`` cannot express the default arguments."""

    def __call__(
        self,
        config: dict[Any, Any] | None,
        output_root: Path | str = "output",
        backend: str | None = None,
    ) -> Any: ...


#: 没装包时这两个 import 会失败，_rss_root() 靠 `is not None` 守卫后再调用，
#: 所以声明成「可调用或 None」—— 否则 mypy 不允许把 None 赋进来。
load_yaml_config: Callable[[str | Path], dict[Any, Any]] | None
resolve_root: _ResolveRoot | None
try:
    from bilibili_podcast.config_loader import load_yaml_config
    from bilibili_podcast.store import resolve_root
except Exception:  # pragma: no cover - 没装包时只能看本地磁盘
    load_yaml_config = None
    resolve_root = None

#: Hard limit for one pipeline run. A full re-download of every episode can take
#: a long time, but not hours — a hung stage must not block the weekly report
#: forever, so the run is killed and reported as a timeout.
RUN_TIMEOUT_SEC = 4 * 3600


def _snapshot_local(rss_dir: Path, target: Path) -> None:
    if target.exists():
        return
    target.mkdir(parents=True, exist_ok=True)
    if not rss_dir.is_dir():
        return
    for path in sorted(rss_dir.rglob("*.xml")):
        dest = target / path.relative_to(rss_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(path.read_bytes())


def _snapshot_remote(rss_root: Any, target: Path) -> None:
    """Copy the RSS tree out of object storage into a local directory.

    The RSS feeds live wherever the pipeline wrote them.  With the object
    storage backend that is the bucket, not this disk, so the snapshot has to
    pull them down — otherwise "before" and "after" are both empty and every
    week looks like "no change".

    The listing is taken from the store rather than by walking the tree, so
    one LIST call covers the whole feed directory.
    """
    if target.exists():
        return
    target.mkdir(parents=True, exist_ok=True)
    store = rss_root.store
    prefix = str(rss_root).strip("/")
    base = f"{prefix}/" if prefix else ""
    for key in sorted(store.list_objects(prefix)):
        if base and not key.startswith(base):
            continue
        rel = key[len(base) :]
        if not rel.endswith(".xml"):
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(store.get_bytes(key))


def _rss_root(root: Path) -> Any:
    """Resolve the ``rss/`` directory, honouring the configured backend."""
    config_path = root / "config.yaml"
    if config_path.is_file() and load_yaml_config is not None and resolve_root is not None:
        try:
            config = load_yaml_config(config_path)
            return resolve_root(config, root / "output") / "rss"
        except Exception as exc:  # 凭据缺失/配置损坏时退回本地，不该让巡检崩掉
            print(f"[weekly_run] warning: cannot resolve storage backend: {exc}")
    return root / "output" / "rss"


def _snapshot(rss_root: Any, target: Path) -> None:
    """Copy the RSS tree into ``target`` (local dir or object-storage root)."""
    if isinstance(rss_root, Path):
        _snapshot_local(rss_root, target)
    else:
        _snapshot_remote(rss_root, target)


def _cleanup(directory: Path) -> None:
    if not directory.is_dir():
        return
    for path in sorted(directory.rglob("*"), reverse=True):
        if path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()
    directory.rmdir()


def _run_pipeline(root: Path) -> tuple[int, str, bool, float]:
    """Run ``start.sh`` and return ``(returncode, log_text, timed_out, elapsed)``.

    ``stderr`` is folded into ``stdout`` on purpose: one stream keeps the stage
    markers in the order they actually happened, which ``_split_stages`` relies on.
    A timeout is reported as exit code 124 (the shell convention) with the
    partial output kept, so the diff and the verdict still have something to read.
    """
    print(f"[weekly_run] running start.sh in {root} …", flush=True)
    started = time.time()
    timed_out = False
    try:
        proc = subprocess.run(
            ["bash", "start.sh"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # one stream keeps the stage order intact
            text=True,
            timeout=RUN_TIMEOUT_SEC,
        )
        returncode = proc.returncode
        log_text = proc.stdout or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        # TimeoutExpired.stdout 是 bytes | str | None：text=True 之外的调用方
        # 也会抛它。先收进 raw 再收窄，log_text 全程保持 str，行为与原来一致。
        raw = exc.stdout or ""
        log_text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        log_text += f"\n[weekly_run] timeout after {RUN_TIMEOUT_SEC}s\n"
    return returncode, log_text, timed_out, time.time() - started


def _write_diff(before_dir: Path, after_dir: Path, diff_path: Path) -> str:
    """Diff the two snapshots with the companion tool and return the report text."""
    diff_proc = subprocess.run(
        [sys.executable, str(DIFF_TOOL), str(before_dir), str(after_dir)],
        capture_output=True,
        text=True,
    )
    diff_text = diff_proc.stdout or ""
    diff_path.write_text(diff_text, encoding="utf-8")
    return diff_text


def _prepare_reports(root: Path) -> tuple[Path, Path, Path, Path]:
    """Create ``reports/`` and return ``(log, diff, before, after)`` paths.

    One timestamp for all four keeps a single run's artefacts together in a
    directory listing.
    """
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return (
        reports / f"run-{stamp}.log",
        reports / f"rss-diff-{stamp}.txt",
        reports / f"rss-before-{stamp}",
        reports / f"rss-after-{stamp}",
    )


def _diagnose(log_text: str, returncode: int) -> dict[str, Any]:
    """Work out what failed and why, keyed the way the summary expects it.

    Only a failing stage is worth classifying: a healthy run still logs
    recoverable yt-dlp warnings, and those are not "the pipeline failed".
    A traceback anywhere in a failing stage means our code is at fault even if
    the same stage also logged a network hiccup — ``_verdict`` handles that
    ordering.  Stages may exit 0 while individual episodes fail, so the stage
    summary alone cannot tell whether the round was really complete.
    """
    codes = _stage_codes(log_text)
    failed_stages = {name: code for name, code in codes.items() if code != 0}
    stage_logs = _split_stages(log_text)
    failed_logs = (
        "\n".join(stage_logs.get(name, "") for name in failed_stages) if failed_stages else ""
    )
    buckets = _classify(failed_logs)
    task_failures = _task_failures(log_text)
    dependency_issues = _dependency_issues(log_text)
    ok, verdict = _verdict(returncode, failed_stages, buckets, task_failures, dependency_issues)
    return {
        "ok": ok,
        "exit_code": returncode,
        "stage_codes": codes,
        "failed_stages": failed_stages,
        "cookie_issues": buckets["cookie"],
        "network_issues": buckets["network"],
        "code_issues": buckets["code"],
        "dependency_issues": dependency_issues,
        "task_failures": task_failures,
        "verdict": verdict,
    }


def _print_summary(summary: dict[str, Any], elapsed: float) -> None:
    """Print the human-readable header lines, then the JSON the agent reads."""
    print(f"[weekly_run] exit={summary['exit_code']} elapsed={elapsed:.0f}s")
    print(f"[weekly_run] stages: {summary['stage_codes']}")
    print(f"[weekly_run] log: {summary['log']}")
    print(f"[weekly_run] diff: {summary['diff']}")
    print("--- SUMMARY_JSON ---")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(HERE.parent))
    parser.add_argument("--keep-snapshots", action="store_true")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    log_path, diff_path, before_dir, after_dir = _prepare_reports(root)

    # The feeds may live in object storage, so the snapshot has to follow the
    # configured backend instead of assuming a local ``output/rss`` directory.
    # The root is resolved again for the second snapshot: the object store
    # caches its listing, so a reused handle would hand back the "before"
    # listing again and hide every change.
    _snapshot(_rss_root(root), before_dir)

    returncode, log_text, timed_out, elapsed = _run_pipeline(root)
    log_path.write_text(log_text, encoding="utf-8")

    _snapshot(_rss_root(root), after_dir)
    diff_text = _write_diff(before_dir, after_dir, diff_path)

    diagnosis = _diagnose(log_text, returncode)
    summary = {
        "ok": diagnosis["ok"],
        "exit_code": diagnosis["exit_code"],
        "timed_out": timed_out,
        "elapsed_sec": round(elapsed, 1),
        "stage_codes": diagnosis["stage_codes"],
        "failed_stages": diagnosis["failed_stages"],
        "log": str(log_path),
        "diff": str(diff_path),
        "cookie_issues": diagnosis["cookie_issues"],
        "network_issues": diagnosis["network_issues"],
        "code_issues": diagnosis["code_issues"],
        "dependency_issues": diagnosis["dependency_issues"],
        "task_failures": diagnosis["task_failures"],
        "verdict": diagnosis["verdict"],
        "diff_text": diff_text,
        "log_tail": log_text.splitlines()[-40:],
    }

    if not args.keep_snapshots:
        _cleanup(before_dir)
        _cleanup(after_dir)

    _print_summary(summary, elapsed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
