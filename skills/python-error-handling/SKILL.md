---
name: python-error-handling
description: 在 Python 项目里审计或修改「异常被捕获后如何记账」时使用。提供「静默吞异常」与「失败后记账仍按成功」两类缺陷的判定标准、扫描脚本、以及修复时保持对外契约不变的验证方法，保证容错设计与数据安全不冲突。
version: 0.1.0
---

# Python 异常处理与失败记账

适用于「代码里有大量 `except` 做容错，要判断哪些是设计、哪些是真缺陷」的场景。
核心命题只有一个：**捕获异常本身不是缺陷；缺陷是「异常被捕获后，记账仍按成功处理」。**

与另外两个 skill 的分工：`python-split-refactor` 管搬迁代码，`python-lint-cleanup` 管修规则报错，
这个管**异常路径的语义**。它不是机械改动——判断「这个 except 该不该改」需要读懂下游怎么用返回值。

## 1. 两类缺陷的定义

### 1.1 静默吞异常（低危，多为设计）

`except` 的 body 只有 `pass` 或 `continue`，且**不涉及破坏性操作、不构成对外承诺**。

本仓库实测 70 个 `except` 处理器中只有 2 个属于此类，逐一读上下文后确认都安全：

| 位置 | 形态 | 为什么安全 |
|---|---|---|
| `src/bilibili_podcast/cli/gen_index.py:89` | `except (OSError, json.JSONDecodeError): continue` | 只影响 index.html 横幅的「最新视频」装饰，解析失败跳过该 sid，不删任何东西 |
| `tools/weekly_diagnose.py:142` | `except ValueError: continue` | 只影响日志统计里一个 stage 的 exit code 计数，格式异常的行跳过 |

**判定关键**：不要看 body 是不是 `pass`/`continue`，要看**跳过之后调用方少了什么信息**。

### 1.2 失败后记账仍按成功（高危，会丢数据）

`except` 捕获后 `continue`，但**循环外的记账变量仍被赋值为「全部成功」**。
调用方据此认为操作已完成，下轮不再重试——**失败被永久固化**。

本仓库两个真实案例，都是同一模式：

**案例 A：`_walk_local_keys` 让 stat 失败的文件被远端删除**（已修 `d9c8d0d`）

```python
# 修复前 src/bilibili_podcast/storage/_sync.py
for key in ...:
    try:
        sizes[key] = os.path.getsize(abs_path)
    except OSError:
        continue          # ← key 从 sizes 里消失
# sync() 里：
to_delete = sorted(set(remote) - set(local_sizes))   # ← 消失的 key 被判为「远端多余」
client.delete_object(Bucket=bucket, Key=key)          # ← 真的删了
```

`sizes` 里缺一个 key 与「文件已删除」**不可区分**，而 `sync` 的镜像语义正是「远端多出来的就删」。
权限抖动、网络盘抖动、并发改名都会触发**永久删除**。

**案例 B：`prune` 把删不掉的合集报告为已删除**（已修 `ff157f8`）

```python
# 修复前 src/bilibili_podcast/cli/prune.py
names, paths = _scan(output_root, kind, keep)   # names 是全量 sid
for p in paths:
    try:
        remove_tree(p)
    except Exception as e:
        logger.warning(f"===> failed to prune {p}: {e}")
        continue
deleted[kind] = names      # ← 无条件赋全量，失败的 sid 也算「已删除」
```

`deleted` 是对外承诺「已经不在磁盘上」，调用方据此认为空间已释放、下轮不再重试。

## 2. 动手前必查

### 2.1 先确认 except 的**方向**是保守还是危险

同一个 `except OSError` 在不同位置语义完全相反：

```python
# 保守方向：失败 → 视为「不同」→ 会上传（多传一次，安全）
# src/bilibili_podcast/storage/_compare.py:79-82
try:
    local_size = os.path.getsize(local_path)
except OSError:
    return False

# 危险方向：失败 → 视为「不存在」→ 会删除（误删，不可逆）
# 修复前的 src/bilibili_podcast/storage/_sync.py:58-61
try:
    sizes[key] = os.path.getsize(abs_path)
except OSError:
    continue
```

**判据**：把这个 key 从返回值里拿掉之后，下游的集合运算会不会把它归到「该删」的一侧？
会 → 危险方向。归到「该重传/该跳过」的一侧 → 保守方向。

### 2.2 扫描脚本（两个都要跑）

```bash
# 1) 找出真正静默的 handler（body 只有 pass/continue）
.venv/bin/python - <<'PY'
import ast, pathlib
for base in ("src", "tools"):
    for p in sorted(pathlib.Path(base).rglob("*.py")):
        t = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(t):
            if isinstance(n, ast.ExceptHandler) and len(n.body) == 1 \
               and isinstance(n.body[0], (ast.Pass, ast.Continue)):
                kind = "bare" if n.type is None else ast.unparse(n.type)
                print(f"{p}:{n.lineno} {kind} -> {type(n.body[0]).__name__}")
PY

# 2) 找出「破坏性操作 + except continue」的高危组合
.venv/bin/python - <<'PY'
import ast, pathlib
DESTRUCT = {"delete_object","unlink","rmtree","remove","delete","remove_tree","unlink_missing_ok"}
for base in ("src", "tools"):
    for p in sorted(pathlib.Path(base).rglob("*.py")):
        t = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(t):
            if not isinstance(n, (ast.For, ast.While)): continue
            for h in ast.walk(n):
                if not (isinstance(h, ast.ExceptHandler) and len(h.body) == 1
                        and isinstance(h.body[0], ast.Continue)): continue
                for c in ast.walk(n):
                    if isinstance(c, ast.Call) and c.lineno < h.lineno:
                        fn = c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "")
                        if fn in DESTRUCT:
                            print(f"{p}:{h.lineno} {fn} before except-continue")
                            break
PY
```

**脚本只是候选清单，不是结论**。本仓库历史上有过 6 次扫描器误报：

- 把 `except` 里的赋值当「吞异常」（实际是打包成 `(key, e)` yield 给调用方统一处理）
- 把路径拼接的 `/` 当除法（50+ 条噪声）
- 把有前置守卫的 `[0]` 下标当越界风险（15 处全有守卫）
- 把保护在**被调函数内部**的循环体判为无保护（如 `cli/summarize.py:101`，保护在 `_summarize_one` 里）
- 把 mock 断言（`assert_not_called` / `assert_called_once_with`）漏掉，导致误报「无断言测试」

**每一条候选都必须读源码确认**，尤其要看：docstring 有没有明说这是设计、调用方怎么用返回值。

### 2.3 确认这个 except 是不是「有意的容错」

本仓库有 21 处 `except Exception`，几乎全是同一个设计意图：
**单个视频/合集失败不中断整轮**。判断它是不是缺陷，看**失败有没有下游处理**：

```python
# 有下游处理 → 设计，不是缺陷
# src/bilibili_podcast/storage/_pull.py:139-141（生成器内）
try:
    outcome = fetch(key)
except Exception as e:
    yield key, e            # 打包交给调用方

# 调用方 src/bilibili_podcast/storage/_pull.py:167-169
logger.error(f"===> failed to download {key}: {outcome}")
result.failed.append(key)   # 记进 failed 列表
```

## 3. 修复时的等价性要求

### 3.1 记账变量必须改成「成功才 append」

不要在循环外无条件赋值，改成循环内成功路径 append：

```python
removed: list[str] = []
for p in paths:
    try:
        remove_tree(p)
    except Exception as e:
        logger.warning(f"===> failed to prune {p}: {e}")
        continue
    removed.append(p.name)      # ← 只有成功才记账
deleted[kind] = removed
```

### 3.2 「无法判断」必须显式排除，不能当成「不存在」

`_sync` 的修法是让「读不到大小」的文件既不上传也不删除：

```python
def _walk_local_keys(local_root: str) -> tuple[dict[str, int], list[str]]:
    """返回 (sizes, unreadable)。

    A key missing from ``sizes`` is indistinguishable from a deleted file,
    and :func:`sync` deletes remote-only keys, so silently skipping it would
    erase the remote object because of a transient stat failure.
    """
    sizes: dict[str, int] = {}
    unreadable: list[str] = []
    for key, abs_path in _iter_files(local_root):
        try:
            sizes[key] = os.path.getsize(abs_path)
        except OSError as e:
            logger.error(f"===> failed to stat {key}: {e}")
            unreadable.append(key)
    return sizes, sorted(unreadable)

# sync() 里：
to_delete = sorted(set(to_delete) - set(unreadable))
failed = sorted(upload_failed + unreadable) + delete_failed
```

**注意拼接顺序**：`upload_failed + unreadable` 整体排序在前、`delete_failed` 追加在后。
改成整体排序会改变 `failed` 列表顺序，破坏现有测试断言。

### 3.3 验证必须用真实故障，不能只用 mock

`getsize` 失败用**断链符号链接**就能真实触发，不需要 mock：

```bash
ln -s /nonexistent/target /tmp/t/b.txt
# os.path.getsize 真实抛 FileNotFoundError
```

修复前后各跑一次，对比 `to_delete` 与日志。变异测试确认断言有效：
把保护逻辑去掉后，必须有测试失败（`===> deleted b.txt` 出现在日志里）。

### 3.4 每轮回归清单

```bash
.venv/bin/ruff check .
.venv/bin/ruff format --check src tests tools
.venv/bin/mypy src tools
.venv/bin/pytest -q --cov=bilibili_podcast --cov-report=term
```

外加：新增 `noqa` / `type: ignore` 必须为 0；`tests/` 只增不改；
`src` + `tools` 的单函数 ≤50 行、单文件 ≤400 行不得因修复而超限
（`_sync.py` 的 `sync` 曾因修复涨到 59 行，需要拆出 `_delete_all` 与 `_plan_mirror`）。

## 4. 什么情况该停下来问用户

修复往往要改**对外语义**，这与「行为不变」直接冲突，必须先确认：

- 返回值结构变化（如 `_walk_local_keys` 从 `dict` 变成 `tuple`）——即使只有 1 个调用方
- 新增失败态字段（如 `PruneResult` 加 `failed`）——影响调用方打印与退出码
- 删除语义变化（从「镜像删除」变成「保守删除」）——可能留下垃圾对象

本仓库的 `_sync` 数据丢失修复就是等用户批准方案 A 才动手的
（另两个选项是「保持现状记为已知风险」与「只加日志不改删除行为」）。

## 5. 禁止事项

- 不加 `# noqa` / `# type: ignore` 掩盖问题
- 不为了「消掉 except」把有意的容错改成异常传播（会中断整轮任务）
- 不把「无法判断」的状态静默归入「不存在」或「已成功」
- 不改测试来配合新结构（只增不改）
- 不在没读下游调用方的情况下动记账逻辑

## 6. 汇报口径

每轮说明：扫描命中多少处、逐个核对后多少是真缺陷、多少是设计、
修复改了什么对外语义（若有）、变异测试证明断言有效、以及全量验收数字。
