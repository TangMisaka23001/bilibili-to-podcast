"""Log classification rules for the weekly report.

Everything here is pure text analysis: given the captured pipeline log, decide
which stage failed, whether an expired cookie / a network hiccup / our own code
is to blame, and which individual episodes were dropped even though no stage
crashed.  ``weekly_run.py`` owns the side effects (running ``start.sh``,
snapshotting the RSS tree, writing reports); this module owns the judgement.

Kept apart because the pattern tables are long, reference-heavy, and change on
a different cadence than the orchestration: a new failure signature means
editing a list here, not touching the runner.
"""

from __future__ import annotations

import re

#: Patterns that mean "the outside world misbehaved" — never a code bug.
NETWORK_PATTERNS = [
    (r"HTTP Error 5\d\d", "服务端返回 5xx"),
    (r"HTTP Error 412", "请求被风控拦截 (412)"),
    (r"HTTP Error 567", "CDN 拒绝匿名请求 (567)"),
    (r"\b567 Server Error", "CDN 拒绝匿名请求 (567)"),
    (r"\b(?:412|429|503) Server Error", "CDN 返回错误状态"),
    (r"code\": ?-352", "B站风控拦截 (-352)"),
    (r"Connection (?:reset|aborted|refused|timed out)", "连接被中断"),
    (r"Read timed out|timed out|Timeout", "请求超时"),
    (r"Max retries exceeded|Temporary failure in name resolution", "网络不可达"),
    (r"Remote end closed connection", "远端断开连接"),
    (r"SSL|TLS", "TLS 握手失败"),
    (r"curl:\s*\(\d+\)", "curl 传输错误"),
    (r"Name or service not known|Temporary failure", "域名解析失败"),
    (r"download interrupted at \d+ bytes", "下载被中断"),
]

#: Patterns that mean "our cookie is no longer usable" — the user has to renew
#: it, we cannot fix that from code.
COOKIE_PATTERNS = [
    (r"code\": ?-101", "账号未登录 (-101)"),
    (r"no SESSDATA|SESSDATA", "cookie 中缺少/失效 sessdata"),
    (r"账号.*(失效|过期|封禁)", "账号状态异常"),
    (r"credential", "凭据缺失"),
]

#: Patterns that mean "our own code is broken".
CODE_PATTERNS = [
    (r"Traceback \(most recent call last\)", "Python 抛出未捕获异常"),
    (r"^\s*File \"[^\"]+\", line \d+", "异常栈帧"),
    (
        r"\b(?:KeyError|TypeError|AttributeError|ValueError|IndexError|NameError|"
        r"FileNotFoundError|PermissionError|OSError|JSONDecodeError|AssertionError|"
        r"ModuleNotFoundError|ImportError)\b",
        "代码异常类型",
    ),
    (r"===> stage \S+ failed with exit code", "阶段执行失败"),
]

#: Patterns that mean "a system dependency is missing".  Not a bug in the
#: pipeline, but it kills a stage just as hard, so it must not be dismissed
#: as "unknown" either.
DEPENDENCY_PATTERNS = [
    (r"ffprobe and ffmpeg not found", "ffmpeg/ffprobe 未安装"),
    (r"No such file or directory: 'ffmpeg'", "ffmpeg 未安装"),
]

STAGE_MARKER = re.compile(r"^===> stage: (\S+)\s*$")
STAGE_SUMMARY = re.compile(r"^===> stage summary: (.+)$")

#: Our own logger writes ``<ts> - <logger> - <level> - <message>``.  Anything
#: at ERROR level coming from ``bilibili_podcast`` is a task-level failure: a
#: stage may exit 0 while individual episodes failed — by design, one broken
#: video must not stop the whole round — and the dropped episodes would
#: otherwise go unnoticed.  yt-dlp's own output ("ERROR: ...") never matches
#: this shape, so recoverable format fallbacks are not misread as failures.
TASK_ERROR_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} - bilibili_podcast[\w.]* - ERROR - (?P<msg>.*)$"
)

#: Labels for task-level failures, most specific first.
TASK_FAILURE_PATTERNS = [
    (
        r"ffprobe and ffmpeg not found|No such file or directory: 'ffmpeg'",
        "缺少 ffmpeg/ffprobe，音频抽取失败",
    ),
    (r"playurl mirror fallback failed", "播放地址回退失败，音频未取到"),
    (r"audio missing", "音频缺失"),
]

BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")


def _classify(text: str) -> dict[str, list[dict]]:
    """Bucket log lines into cookie / network / code buckets.

    A line can belong to more than one bucket, but each bucket keeps its own
    short list so the agent can decide what to do with it.
    """
    buckets: dict[str, list[dict]] = {"cookie": [], "network": [], "code": []}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        for name, patterns in (
            ("cookie", COOKIE_PATTERNS),
            ("network", NETWORK_PATTERNS),
            ("code", CODE_PATTERNS),
        ):
            for pattern, label in patterns:
                if re.search(pattern, stripped):
                    buckets[name].append({"label": label, "line": stripped[:400]})
                    break
    return buckets


def _split_stages(log_text: str) -> dict[str, str]:
    """Split the log into per-stage chunks using start.sh's stage markers."""
    stages: dict[str, list[str]] = {}
    current = "startup"
    for line in log_text.splitlines():
        marker = STAGE_MARKER.match(line.strip())
        if marker:
            current = marker.group(1)
            stages.setdefault(current, [])
            continue
        stages.setdefault(current, []).append(line)
    return {name: "\n".join(lines) for name, lines in stages.items()}


def _stage_codes(log_text: str) -> dict[str, int]:
    """Read the exit code of every stage from start.sh's summary line."""
    codes: dict[str, int] = {}
    for line in log_text.splitlines():
        match = STAGE_SUMMARY.match(line.strip())
        if not match:
            continue
        for item in match.group(1).split():
            if "=" not in item:
                continue
            name, _, value = item.partition("=")
            try:
                codes[name] = int(value)
            except ValueError:
                continue
    return codes


def _task_failures(log_text: str) -> list[dict]:
    """Collect task-level failures from our own logger's ERROR lines.

    A stage can exit 0 while individual episodes failed — one broken video
    must not stop the whole round.  The stage summary then stays green and the
    dropped episodes go unnoticed, so the ERROR lines are collected here.

    Only ``bilibili_podcast`` loggers count: yt-dlp writes its own
    ``ERROR: ...`` output, which is usually recoverable (the playurl fallback
    picks the episode up) and must not be reported as a failure.
    """
    failures: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in log_text.splitlines():
        match = TASK_ERROR_RE.match(line.strip())
        if not match:
            continue
        message = match.group("msg").strip()
        label = ""
        for pattern, name in TASK_FAILURE_PATTERNS:
            if re.search(pattern, message):
                label = name
                break
        key = (label, message)
        if key in seen:
            continue
        seen.add(key)
        failures.append(
            {
                "label": label or "任务级失败",
                "line": message[:400],
                "episodes": sorted(set(BV_RE.findall(message))),
            }
        )
    return failures


def _dependency_issues(log_text: str) -> list[dict]:
    """Find "a system dependency is missing" lines in the log.

    Not a bug in the pipeline, but it kills a stage just as hard, so it must
    not be dismissed as "unknown" either.
    """
    issues: list[dict] = []
    seen: set[str] = set()
    for line in log_text.splitlines():
        for pattern, label in DEPENDENCY_PATTERNS:
            if not re.search(pattern, line):
                continue
            if label in seen:
                break
            seen.add(label)
            issues.append({"label": label, "line": line.strip()[:400]})
            break
    return issues


def _verdict(
    returncode: int,
    failed_stages: dict[str, int],
    buckets: dict[str, list[dict]],
    task_failures: list[dict],
    dependency_issues: list[dict],
) -> tuple[bool, str]:
    """Decide whether the round was complete, and what to blame for it.

    A stage may exit 0 while individual episodes failed — by design, one
    broken video must not stop the whole round — so the stage summary alone
    cannot tell whether the round was really complete.
    """
    ok = returncode == 0 and not failed_stages and not task_failures
    if buckets["code"]:
        return ok, "code"
    if buckets["cookie"]:
        return ok, "cookie"
    if buckets["network"]:
        return ok, "network"
    if task_failures:
        # No stage crashed and no credential/network trouble: the round ran
        # but some episodes did not make it into the feeds.  A missing system
        # dependency explains it; anything else is a code problem.
        return ok, "dependency" if dependency_issues else "code"
    return ok, "ok"
