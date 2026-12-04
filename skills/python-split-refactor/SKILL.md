---
name: python-split-refactor
description: 在 Python 项目里做「拆分过长函数 / 过大文件」这类纯搬迁式重构时使用。提供拆前必查清单、AST 等价性校验脚本与四个已踩过的坑，保证对外契约与运行时行为不变。
version: 0.1.0
---

# Python 拆分式重构

适用于「把超过行数上限的函数或文件拆开，但业务行为一个字都不能变」的场景。
核心命题只有一个：**如何证明这是一次纯搬迁，而不是一次改写。**

## 1. 动手前必查（顺序不能颠倒）

### 1.1 先找测试打点

拆分最大的风险不是写错代码，而是**测试用 monkeypatch 打在模块属性上，符号被搬走后 patch 失效**。
先把这些 grep 出来，逐条记下「哪个符号必须仍是谁的属性」：

```bash
grep -rn 'monkeypatch.setattr\|mock.patch\|patch(' --include=*.py tests/
grep -rn 'from <包>.<模块> import' --include=*.py src/ tests/
```

判定规则：

| patch 写法 | 约束 |
|---|---|
| `monkeypatch.setattr(mod, "sym", ...)` | `sym` 必须仍是 `mod` 的模块属性 |
| `monkeypatch.setattr("pkg.mod.sym", ...)` | 同上，字符串路径等价于对象属性路径 |
| `patch("pkg.mod.requests.get")` | `requests` 必须仍是 `mod` 属性（被测函数须经模块属性查找，不能 `from requests import get`） |

**推论（易错）**：被测代码内部必须通过**模块属性**查找被 patch 的符号。
若写成 `from bilibili_podcast.storage import make_s3_client` 后直接调用，
`monkeypatch.setattr(store_mod, "make_s3_client", ...)` 就不生效。
正确写法是在门面模块里 `import` 后经由本模块命名空间调用，并加注释说明原因。

### 1.2 确认没有循环依赖

拆成包时，子模块之间可能互相需要对方的类型。拆前先看目标模块的 import：

```bash
grep -n '^from\|^import' <目标模块>.py
```

若 A 需要 B 的类、B 也需要 A 的类，**不要让两边都写前向引用字符串**——改成让其中一边把参数标注为 `Any`，并注明原因。
注解在 `from __future__ import annotations` 下不参与运行，改它不改行为。

### 1.3 确认打包配置能发现新子包

`pyproject.toml` 里若是 `[tool.setuptools.packages.find] where = ["src"]`，
子包会被自动发现，无需改配置。其他写法（如显式 `packages = [...]`）必须同步更新。

editable 安装要确认 `.pth` 是纯路径注入（内容就是 `src` 绝对路径），而非带 finder 映射的版本；后者可能不认新子包。

## 2. 拆完必须做的等价性校验

不要靠「我看着没改」下结论。跑这三关：

### 2.1 AST 逐定义比对（证明纯搬迁）

把旧文件存到 `/tmp` 留底，新旧都解析成 AST，按 `(所属类, 成员名)` 归一化后比较 `ast.dump()`：

```python
import ast, pathlib

def defs(paths):
    out = {}
    for p in paths:
        tree = ast.parse(pathlib.Path(p).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[("<module>", node.name)] = ast.dump(node)
            elif isinstance(node, ast.ClassDef):
                out[("<module>", node.name)] = ast.dump(node)
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out[(node.name, sub.name)] = ast.dump(sub)
    return out

old = defs(["/tmp/old_module.py"])
new = defs(sorted(str(p) for p in pathlib.Path("src/pkg/new_pkg").glob("*.py")))
print("旧独有:", sorted(set(old) - set(new)) or "无")
print("新独有:", sorted(set(new) - set(old)) or "无")
changed = sorted(k for k in set(old) & set(new) if old[k] != new[k])
print("AST 有差异:", len(changed))
for k in changed:
    o, n = old[k], new[k]
    for i, (a, b) in enumerate(zip(o, n)):
        if a != b:
            print("  ✗", k)
            print("     旧:", o[max(0, i-60):i+60])
            print("     新:", n[max(0, i-60):i+60])
            break
```

**验收**：「旧独有 / 新独有」必须都是「无」；「AST 有差异」必须为 0，
或者每一处差异都能指名道姓说出理由（例如「为了破循环依赖把注解改成 Any」）。

### 2.2 签名比对（证明对外契约不变）

用 `inspect.signature(fn).parameters` 的**名字列表**比对，不要用字符串切分——
`inspect` 把 `*` / `**` 记在 `kind` 里而不在 `name` 里，用 `str(signature)` 切逗号会把返回注解当成参数名，产生大量假阳性。

同时确认 `__all__` 前后一致（用 `ast.literal_eval` 取旧文件的 `__all__` 字面量来比）。

### 2.3 工具链全套

```bash
.venv/bin/mypy src
.venv/bin/ruff check --output-format=concise
.venv/bin/python -m pytest -q --cov=<包名> --cov-report=term-missing
git status --porcelain tests/                      # 必须为空
git diff -U0 | grep '^+' | grep -c 'noqa\|type: ignore'   # 必须为 0
```

## 3. 四个已踩过的坑

### 3.1 ruff format 的「待格式化文件数」会因拆分而虚涨

拆 1 个文件成 6 个，`ruff format --check` 的失败文件数会从 52 涨到 57，
但**实质格式债务没变**。要证明这点，比的是**差异行数**而不是文件数：

```bash
# 旧文件存底后单独跑
.venv/bin/ruff format --check --diff /tmp/old_module.py 2>/dev/null | grep -c '^[+-]'
# 新包合计
.venv/bin/ruff format --check --diff src/pkg/new_pkg 2>/dev/null | grep -c '^[+-]'
```

注意 `ruff format --check` 默认输出**不带** `Would reformat:` 前缀，
要拿文件名单必须加 `--diff` 再 `grep '^--- '`。

**不要在拆分这一轮顺手跑 `ruff format`**——那属于另一类问题，混在一轮里会让「改了什么」变得无法归因。

### 3.2 拆文件时不要顺手「修」格式

旧文件里如果有缺空行、列表折行等格式问题，搬迁时**逐字保留**。
否则这一轮的 diff 里会混进格式修改，等于一次改了两类问题。
留到专门跑 `ruff format` 的那一轮统一处理。

### 3.3 「≤5 个文件」的计数口径

把一个模块拆成 N 个文件，必然产生 N 个新文件。按**概念**计数：
「拆分某个模块」是一次原子操作，不受文件数上限约束；
只有「同时改动多个不相关模块」才计入上限。

### 3.4 搬迁后必须重算「超限清单」

拆完立刻重新扫一遍，别拿拆之前的清单汇报：

```python
import ast, pathlib
root = pathlib.Path("src")
for p in sorted(root.rglob("*.py")):
    n = len(p.read_text(encoding="utf-8").splitlines())
    if n > 400:
        print(f"{n:5d}  {p}")
    tree = ast.parse(p.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            span = node.end_lineno - node.lineno + 1
            if span > 50:
                print(f"{span:5d}  {p}:{node.lineno} {node.name}")
```

## 4. 禁止事项

- 不许为了让函数「变短」而把一段代码原样搬进新函数、却没降低复杂度——那叫假小函数。
  判据：新函数必须有独立的职责命名，且调用方因此更容易读。
- 不许在拆分过程中加 `# noqa` / `# type: ignore` 来让指标变绿。
- 不许改测试来配合新结构。测试打点是约束，约束不能动，只能让代码去满足它。
- 拆分要能顺带消除真实重复才算加分（两轮实测各消除一处），但**不许为了消除重复而扩大改动范围**。
