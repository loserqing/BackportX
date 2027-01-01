# BackportX 行为契约草案 1

[English](behavior-contract.md) · [契约格式](../src/backportx/contract.schema.json) · [区间示例](../examples/behavior/range.json) · [异常和状态示例](../examples/behavior/state.json)

**Agent 描述调用者能观察到的行为，项目维护者指定可信的参照版本，BackportX 独立核验。** 一条契约同时回答两个问题。今天可以用哪些具体输入复验这次改动？将来需要在哪个范围内证明它和参照实现等价？

命令行已支持可选契约。当前执行具体用例，范围证明仍标记为未证明。

## 一个例子

维护分支的区间长度一直按终点减起点计算。上游把反向区间的长度改成了零。Agent 提交补丁时应分开列出需要引入的行为和需要保留的行为。

| 契约条款 | 参照实现 | 本次检查的输入与预期 | 将来希望证明的范围 |
| --- | --- | --- | --- |
| 修复反向区间 | 上游修复后 | (8, 3) 和 (20, 0) 都返回 0 | 起点 5 至 20，终点 0 至 4 |
| 保留正向区间 | 目标旧版 | (1, 8) 返回 7 | 起点 0 至 4，终点 5 至 20 |

每个范围含 80 组整数。即使三组用例都通过，仍有 157 组未被这三条用例覆盖。两个范围也未覆盖起终点相等、负数等情形。原项目的边界测试仍要执行。不能从两次返回零推断出整个范围的期望值，完整范围的比较依据是对应的参照实现。

同一条规则可绑定 Java 的 `Window.length(int, int)` 或 Python 的 `window.length(start, end)`。每种语言分别和自己的参照版本比较，无需让 Java 和 Python 项目相互调用。

## 谁决定验收条件

| 环节 | 负责方 | 输入和产物 |
| --- | --- | --- |
| 提议 | 编程 Agent | 读取上游变更、测试和维护分支公开入口。给出独立的 JSON 提案，包含意图、依据、输入域、具体用例和观察结果 |
| 确认 | 维护者或可信 CI | 核实依据，固定上游前后版本、目标基线、原有套件、制品、绑定和提案摘要。补丁作者不能自行删减条件 |
| 执行 | 语言适配器 | 从已审核的绑定中选择入口，生成额外的 JUnit 或 pytest 用例。将每个条款与用例映射到原生测试标识 |
| 判定 | 独立 Verify | 保留原有测试、回滚、兼容性和历史制品审计。按生产补丁和观测摘要关联报告 |
| 后续证明 | 可选证明后端 | 读取同一条款的输入域、参照版本和观察项，单独报告证明范围、假设、工具版本及结果 |

建议在生成候选补丁前冻结提案。修改契约后重做基线验证，不能复用旧报告。摘要只能识别文件内容。若提案和预期摘要都由提交补丁的 Agent 控制，无法证明条款经过独立审核。工具核对提案的原始字节摘要，审批由维护者或可信 CI 完成。

## Agent 如何写契约

每个文件对应一个逻辑操作。以下片段是一条独立的修复条款，完整文件见[示例](../examples/behavior/range.json)。

```json
{
  "id": "reversed",
  "kind": "repair",
  "basis": "Upstream Window.length and window.length after the fix",
  "scope": "all_in_domain",
  "inputs": {
    "start": {"type": "integer", "minimum": 5, "maximum": 20},
    "end": {"type": "integer", "minimum": 0, "maximum": 4}
  },
  "cases": [
    {"id": "reversed-short", "given": {"start": 8, "end": 3}, "expect": {"returns": 0}}
  ]
}
```

- `operation` 是项目认可的逻辑名称。项目在独立绑定中指定各版本的真实入口、重载、参数转换、对象初始化和结果提取方法。契约不能指定可执行代码、导入路径、命令或放行结论。
- `basis` 说明依据。真实项目宜填可复核的提交、测试标识或文档位置。缺乏依据时留给维护者确认。自然语言本身不参与判定。
- `inputs` 定义本条款的前置条件。第一版仅支持有界整数、有长度上限的字符串、布尔值和空值。参数的可取组合为各域的笛卡尔积。无法精确描述的条件只提交具体用例，不能悄悄放宽为更大的范围。
- `given` 必须给齐所有输入。每条规则至少有一个见证。重复键、重复具体输入、越界值、额外参数以及非整数数字均拒绝。不同条款的抽象范围可能有交集，当前校验器不判定所有范围是否冲突。
- `expect` 在 `returns` 与 `raises` 中二选一，允许同时给出调用后的 `state`。例如空队列操作抛出逻辑错误 `empty-queue` 后，长度仍为 0。同一条款观察的状态字段必须一致。未声明的内部状态不在结论内。
- `scope=examples` 只要求逐例检查。`all_in_domain` 额外请求范围证明。提案不能填写证明结果。

格式校验复用 [JSON Schema 2020-12](https://json-schema.org/draft/2020-12) 和 [python-jsonschema](https://python-jsonschema.readthedocs.io/en/stable/validate/)。[校验器](../src/backportx/behavior_proposal.py)还会检查条款标识和输入范围。[原生绑定](../src/backportx/native_cases.py)支持已有 API 的修复与保留、精确异常类型和调用后状态检查。新增 API 目前仅支持生成计划，提交给执行器时会被拦截。

## 自动生成 API 映射

从源码安装 `.[python-verify,behavior]`。准备可信的上游修复前后、维护分支和三组原生测试快照。下面两条命令用 Java 演示，Python 项目将两处语言参数换成 `--language python`。先检查项目输入和编译环境，再授予 `--trust-tests`。

```sh
backportx bind --language java --config verification.json \
  --behavior proposal.json --out out/discovery --trust-tests --json
```

`READY_FOR_REVIEW` 表示已生成待审核的 `binding.json` 和 `evidence.json`。这一步不读取候选补丁。核对真实入口、参数顺序、初始化、异常与状态读取方式，并对照上游变更测试和维护分支测试中的调用记录。维护者或受控 CI 审核后，单独保存 `mapping_sha256`，即证据文件的 SHA-256。不要让提交补丁的 Agent 自己批准摘要。

```sh
backportx verify --language java --config verification.json \
  --behavior proposal.json --auto-bind \
  --require-mapping-sha256 "$APPROVED_MAPPING_SHA256" \
  --patch change.patch --out out/verified --trust-tests --json
```

验收会从快照重新推导映射。摘要关联契约原始字节、绑定和源码及测试快照。摘要不匹配、证据不足或存在歧义时停止，不会退回普通验收。原始套件通过后才增加契约用例，原有历史审计与回滚要求保持不变。摘要用于核对内容，制品和构建环境仍需独立审核。

- 当前只支持快照模式下的既有 API 修复，可同时保留历史行为条款。逻辑名末段只用于筛选唯一的变更入口，忽略大小写、连字符和下划线。
- Java 复用 Tree-sitter 与 javac 核实测试调用和 JVM 签名。支持部分静态方法、无参构造的实例、常见异常和可追溯的属性读写。相同参数个数的重载交由维护者确认。
- Python 复用 Griffe、标准库 AST 和符号表检查公开模块函数、位置参数和静态导入。支持直接调用或一层包装。动态分派、跨版本重命名或复杂初始化需独立审核和手写绑定。

## 配置与执行

使用手写映射时，保留原有配置和补丁，增加一对参数。

```sh
backportx verify --language java --config verification.json \
  --patch change.patch --behavior proposal.json --binding approved-java.json \
  --out out/review --trust-tests --json
```

- `--behavior` 指向 Agent 提交的契约。由维护者审核后，把原始文件的 SHA-256 写进受控的 `--binding` 文件。绑定能选择真实代码执行，必须与候选补丁分开管理。
- [Java 配置](../examples/behavior/java.json)和 [Python 配置](../examples/behavior/python.json)使用同一份区间契约。配置包含语言、逻辑操作、摘要、调用入口和参数顺序。Java 静态方法或 Python 模块函数使用完整限定名。
- 对象方法通过 `factory` 指定可无参构造的类，`call` 填方法名。`setup` 将非空初始值作为初始化方法的最后一个参数，空值跳过初始化。`state` 把观察字段映射到无参读取方法，`exceptions` 把错误类别映射到精确的异常类。Java 无返回值时用 `void`，重载的字符串空值可用 `null_types` 指定类型。见[对象绑定示例](behavior-contract.md#native-bindings)。
- 每个提案最多 256 例。输入、结果和观察字段支持字符串、布尔值、整数及空值，Java 整数限 32 位。暂不支持任意对象图、多步业务流程和新增入口执行。绑定不会从不可信文本中推断任意可执行表达式。

第一次在 `original/` 运行原始验收，未通过时保持原判，标记 `NOT_RUN`。通过后，Java 从发生变化的上游测试方法中定位历史版本也存在的测试类，在临时副本中追加修复断言，保留用例独立运行。当有多个类可选时，维护者可通过 `host` 明确指定一个两端共有的顶层类。Python 在临时测试树中添加独立 pytest 模块。

第二次重新执行完整验收。原有测试标识、结果和候选版本必须一致，各条契约还要有独立的执行证据。执行两轮会增加耗时。JSON 的 `behavior` 字段列出摘要、用例映射和证明状态。原始文件不改动。

## 差分验证如何解读

以下是条款语义。不同语言保留各自的[原生取证流程](verification.md)。未采集的证据不能推断为已通过。

| 类型 | 参照和基线 | 候选及回滚要求 |
| --- | --- | --- |
| `repair` 修复已有行为 | 上游修复后满足预期。检查上游前后差异及旧版是否确实受影响 | 候选满足预期，回滚后能重现原有失败。旧版本来就通过的用例不能计作新增修复 |
| `preserve` 保留历史行为 | 旧版公开入口必须先通过 | 候选仍通过。新旧要求冲突时保留冲突证据，停止自动放行 |
| `addition` 新增入口 | 用上游修复后作为参照，单独核实目标确实没有这个 API | 候选提供入口且行为符合预期，回滚后恢复原 API 面。测试环境编译失败不能充当入口缺失的证据 |

预期值由 Agent 提议，独立复验参照后才有意义。缺少绑定、测试消失、断言未执行、环境失败均不能算作行为符合。修复用例全部通过时，历史行为冲突或缺少参照制品仍会阻止验收。新增入口的完整差分执行留待后续适配。

## 给形式化验证留出的接口

把每次调用的返回值或规范化异常，以及所选状态字段记为 `Obs`。对输入域 D 和已固定的参照 R，未来证明目标为

```text
对每个 x ∈ D，Obs(候选版本, x) = Obs(R, x)
repair / addition   R = 上游修复后
preserve            R = 目标旧版
```

具体输入还要分别检查参照与提议预期一致。范围证明只涉及声明的可观察行为。两边都实现错了、入口选错了、遗漏业务规则等问题，仍需独立需求或测试补充。必须确认可构造的输入域非空，避免前置条件永不成立。涉及外部服务、时钟或并发时，要明确可复现的环境模型和终止假设。

Java 后端可评估将绑定转成 OpenJML 的规约或 JBMC 的有界检查。Python 后端可先对支持的纯函数评估符号执行。绑定需要明确 Java 整数溢出、Python 整数精度、空值、异常类别和可变对象别名的语义。普通异常、进程崩溃、超时和缺包必须分开处理。

计划中 `UNPROVED` 表示有证明请求但尚无证明，`NOT_REQUESTED` 表示只要求示例检查。将来单独记录反例、限定边界内成立、完整证明、未知和不支持。超时或有限范围未发现反例不能升级为完整证明。任何证明结果均不得覆盖原有回归失败或历史审计受阻。

## 本地复演

从仓库根目录使用 JDK 17 和 Python 3.11 或 3.12。在独立虚拟环境中运行，输出目录必须全新。只运行已审核的示例和测试。

```sh
python -m pip install '.[python-verify,behavior]' 'wheel==0.48.0'
python -m backportx setup --download --coverage
python examples/behavior/behavior.py examples/behavior/range.json
python examples/behavior/checks.py
python examples/behavior/discovery.py
python examples/behavior/replay.py --out out/behavior
```

已有工具可用 `--tools` 指定目录。脚本复用[严格样本](../examples/strict/check.py)，每种语言各跑四种情形，每种两次。到 Java 输出下的 `initial/behavior/` 或 Python 输出下的 `behavior/` 查看计划、测试映射及生成的原生测试。只有正确修复应获准通过。
