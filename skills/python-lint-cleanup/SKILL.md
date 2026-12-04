---
name: python-lint-cleanup
description: 在 Python 项目里分批清理 ruff check 报错时使用。提供按规则族切分批次的口径、六类「自动修复会引入新问题」的判据、以及每轮必须回查的回归清单，保证清 lint 不改动业务行为、不放宽规则、不新增 noqa。
version: 0.1.0
---

# Python lint 分批清理

适用于「`ruff check` 有几十条报错，要分多轮清零，但业务行为一个字都不能变」的场景。
核心命题只有一个：**每一条报错被消掉的方式，必须能证明没有改变运行时行为、也没有让规则集变松。**

与 `python-split-refactor` 的分工：那个管「搬迁代码」，这个管「修规则报错」。
两者都是纯机械改动，但这个的风险不在搬迁，而在**自动修复的副作用**。

## 1. 动手前必查（顺序不能颠倒）

### 1.1 先把报错按规则族归类，不要按文件归类

goal 要求「每轮只改一类问题」。规则族是天然的一类，`--fix` 也是按规则族工作的。

```bash
.venv/bin/ruff check --output-format=concise src tests 2>&1 \
  | grep -oE '\b[A-Z]+[0-9]+\b' | sort | uniq -c | sort -rn
.venv/bin/ruff check --output-format=concise src 2>&1 | grep -v '^Found\|^\[\*\]'
```

**先看 `src` 与 `tests` 的分布**。本项目历史上有过 `tests` 侧报错（39 条）多于 `src` 侧（11 条）的情况，
两边的修法约束完全不同（见 §3.6），不要混在一轮里。

### 1.2 锁定规则集，确认哪些 noqa 是死指令

RUF100（`Unused noqa directive`）只有在对应规则**未启用**时才会报。
所以看到 RUF100 必须先读配置，而不是直接删：

```bash
.venv/bin/python -c "
import tomllib, pathlib
d = tomllib.loads(pathlib.Path('pyproject.toml').read_text())
print('select =', d['tool']['ruff']['lint']['select'])
print('ignore =', d['tool']['ruff']['lint']['ignore'])
print('per-file-ignores =', d['tool']['ruff']['lint'].get('per-file-ignores'))
"
```

**死指令 ≠ 该启用那条规则。** 本项目 `select` 未含 `BLE001`，
因此 4 处 `# noqa: BLE001` 被报 RUF100；`--select BLE001` 实测会新增 **13 条**，
而这些 `except Exception` 是「单个视频/合集失败不中断整轮」的有意容错。
此时正确做法是**删指令、留意图**（§3.1），不是启用规则。

### 1.3 确认每条自动修复的副作用面

`--fix` 会跨规则一起动，`--select` 是唯一的闸门。永远带 `--select`：

```bash
# 先看 diff，再决定要不要应用
.venv/bin/ruff check --select I001 --diff src
# 确认后再应用
.venv/bin/ruff check --select I001 --fix --output-format=concise src
```

不指定 `--select` 的 `--fix` 会顺手把别的规则一起改掉，
等于一轮改了好几类问题，汇报时无法归因。

## 2. 每轮必须回查的回归清单

不要靠「`--fix` 成功了」下结论。改完跑这一整套：

```bash
# 1) 本轮涉及的文件是否全规则干净（防止 --select 修完别的规则还在）
.venv/bin/ruff check --output-format=concise <本轮文件...>

# 2) 总量必须严格下降，且 src/tests 分别下降
.venv/bin/ruff check --output-format=concise src tests 2>&1 | tail -2

# 3) mypy（注解改动必查）
.venv/bin/mypy src

# 4) 测试与覆盖率
.venv/bin/pytest -q --cov=<包名> --cov-report=term

# 5) tests/ 必须零改动
git status --porcelain tests/

# 6) 不得新增 noqa / type: ignore
git diff -U0 | grep -cE '^\+.*(# noqa|# type: ignore)'   # 必须为 0

# 7) 格式债务不得变重（见 §3.5）
```

第 1 项最容易被跳过：只跑 `--select XX` 验证「那类清零了」，
却漏掉本轮文件在其他规则下的报错。

## 3. 六类「自动修复会引入新问题」的判据

### 3.1 RUF100：删指令要留意图

`except Exception as e:  # noqa: BLE001 - 单个 feed 删不掉不该中断整轮`

`--fix` 只会删掉 `# noqa: BLE001` 这一段，**保留 ` - ` 之后的中文说明**——ruff 把 `# noqa:` 之后的
非规则文本当普通注释留着。但有两种情况要手工处理：

- 指令后**没有任何说明文字**（如 `# noqa: BLE001` 单独一条）——`--fix` 删完整条注释，设计理由就丢了。
  此时应补一句说明，而不是让它变成裸的 `except Exception`。
- 指令里带的是规则码而非理由（`# noqa: BLE001  # 业务需要`）——检查删完是否还剩得下来。

**删 noqa 前先确认那条规则真的没启用**（§1.2）。如果规则是启用的，RUF100 就不会出现，
这时删 noqa 会让报错重新冒出来。

### 3.2 UP007 / UP035：改完会留下未用 import

`Union[str, Path]` → `str | Path` 之后，`from typing import Union` 变成死代码。
`--fix` 只改注解、不动 import，于是**自动修复自己新引入一条 F401**。

判定：任何把 `typing.X` / `enum.X` 从「被引用」变成「未被引用」的修复，
都要立刻跑一次 F401 复查并手工删掉那条 import：

```bash
.venv/bin/ruff check --select F401 --output-format=concise <本轮文件...>
```

已实测的组合：`UP007` 留 `typing.Union`；`UP042` 需把 `from enum import Enum`
换成 `StrEnum`（`--fix` 不做这个替换，因为它是 unsafe fix）。

### 3.3 UP037：去引号前必须确认三件事

`def f(x: "Foo")` → `def f(x: Foo)` 依赖注解惰性求值。三处都要满足：

1. 目标文件有 `from __future__ import annotations`；
2. 全仓库没有 `get_type_hints` / `eval_str=True` / `typing.get_type_hints` 调用
   （这些会**真的去求值**注解，循环引用会炸）；
3. 没有 dataclass / pydantic 字段用到这些注解（它们会主动求值）。

```bash
grep -rn 'get_type_hints\|eval_str\|signature(.*eval' --include=*.py src tests
```

三条都过才是零运行时风险。`--fix` 不会替你查这些。

### 3.4 unsafe fix：先证等价，再手改

`--unsafe-fixes` 标的是「大概率等价但可能不等价」的修复，**不要盲跑**。
典型是 `UP042`：`class C(str, Enum)` → `class C(StrEnum)`。

两者实测差异只在**格式化**：`f"{m}"` / `str(m)` 从 `C.SEASON` 变成 `season`。
`==` / `in` / `hash` / dict 查表 / `.value` / `isinstance(m, str)` 全部一致。

所以手改前必须两步验证：

```python
from enum import Enum, StrEnum
class A(str, Enum):   SEASON = "season"
class B(StrEnum):     SEASON = "season"
for cls in (A, B):
    m = cls.SEASON
    print(cls.__name__, m == "season", m in {"season"}, m.value,
          isinstance(m, str), hash(m) == hash("season"), {"season": 1}[m])
```

```bash
# 再确认代码里没有「直接插值成员、不带 .value」的写法
grep -rnE '(f"|f\x27|%|format\()' --include=*.py src tests | grep -E '\.type|Enum'
```

只有「格式化输出不走裸成员」时才是等价改动。另外要确认版本：
`requires-python` 必须 ≥ 3.11（`StrEnum` 自 3.11 起可用）——`--fix` 不看这个。

### 3.5 I001：看 diff 确认是「同段内重排」还是「跨段移动」

I001 是唯一可能影响**导入时机**的规则。判据：

- **同段内重排**（`from urllib.parse import urlparse, parse_qs` → 名字按字母序）——零风险。
- **跨段移动**（第三方挪到本地段之前/之后）——可能改变循环导入的行为，必须逐条看。

```bash
.venv/bin/ruff check --select I001 --diff <文件> 2>&1 | grep -v '^$'
```

I001 的修复有时还会**删掉导入块后的多余空行**。这处要特别回查 `ruff format`：
若该文件本来 format 差异是 0，删空行后仍是 0，说明那处空行本就是 format 眼里的多余；
若从 0 变成非 0，就是 I001 与 format 打架，**停下来看 diff**，别让债务悄悄变重。

### 3.6 tests 侧的约束与 src 侧不同

`tests/*` 有 `per-file-ignores = ["RUF012"]`，但其余规则照常生效。修 tests 侧时：

- **F811 是真问题，不是误报**：`from unittest.mock import patch, MagicMock, call` 的 `call`
  全文件未使用，而文件里有 4 处局部 `async def call()`——`--fix` 会删掉那条 import，
  不会碰局部定义，但**必须先确认 `call` 真的没被当 `mock.call` 用**：
  ```bash
  grep -n '\bcall(' <文件>          # 只命中局部 def 才算安全
  ```
- **RUF059（解包变量未使用）** 在 tests 里常是「为了触发副作用而解包」，
  改成 `_` 前先确认那个返回值真的不需要断言。删断言等于降低测试强度。
- **F401 删 import** 前确认它不是靠「导入即注册」起作用的（如 pytest plugin、`conftest` 里的 fixture 导入）。

## 4. 格式债务：按差异行数比对，不是按文件数

`ruff format --check` 报的是**文件数**，但清 lint 时真正要看的是**本轮有没有让债务变重**。
每轮改完，对本轮每个文件做 HEAD vs 现在 的差异行数对比：

```bash
for f in <本轮文件...>; do
  git show "HEAD:$f" > /tmp/hf.py
  old=$(.venv/bin/ruff format --diff --stdin-filename "$f" < /tmp/hf.py 2>/dev/null \
        | grep '^[+-]' | grep -v '^---\|^+++' | wc -l)
  new=$(.venv/bin/ruff format --diff "$f" 2>/dev/null \
        | grep '^[+-]' | grep -v '^---\|^+++' | wc -l)
  printf "HEAD=%-4s NOW=%-4s  %s\n" "$old" "$new" "$f"
done
```

**`grep -v '^---\|^+++'` 不能省**：不加会把每个文件 2 行 diff 文件头算进去，
让数字虚高、对比失真。

**不要在清 lint 的这一轮顺手跑 `ruff format`**——那属于另一类问题。
混在一轮里，diff 里会同时出现规则修复与格式重排，汇报时无法归因，
而且 format 之后很多 I001 会自动消失，会让「本轮消了几条」算不清。

## 5. 禁止事项

- 不许为了消报错而往 `select` 里加规则、或往 `ignore` / `per-file-ignores` 里加条目。
  规则集是验收标准的一部分，改它等于改判据。
- 不许新增 `# noqa` / `# type: ignore`。清 lint 的成果应该是**净减**。
- 不许删测试、不许改测试来配合修复。测试是约束，只能让代码去满足它。
- 不许把 `except Exception` 改成更窄的异常类型来「顺手改善」——那是改业务行为，
  超出 lint 清理范围，需要单独一轮并先确认容错边界。
- 同一轮不要混两类规则。宁可多跑一轮，也不要让 diff 无法归因。

## 6. 每轮汇报口径

一句话说清「改了什么、用了哪些 skill、验收各项状态」，并附：

- 本轮消掉哪几条规则、各几条、ruff 总数从多少降到多少；
- 若有需要人工判断的地方（unsafe fix、删 noqa 留意图、删死 import），把**判断依据**写出来——
  「实测两种写法 X/Y/Z 全部一致」比「我看过了没问题」有信息量；
- 累积未推送的提交列表（用户可能想一次性推送）；
- 剩余报错的规则族分布，让下一轮的范围一眼可见。
