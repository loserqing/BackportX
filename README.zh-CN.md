# BackportX

**为编程 Agent 和维护者独立验收回移补丁。**

把上游修复移植到旧分支时，Agent 可以让新测试通过，却无意中改变旧系统依赖的行为。把原始补丁、上游变更和旧版测试交给 `backportx verify`，它会检查修复效果、复测旧版行为，再回滚补丁，看原来的失败能否重现。**验收过程不调用大模型。**

[安装与试用](#安装与试用) · [接入 Agent](#独立验证已有补丁) · [行为契约](#行为契约与-api-映射) · [架构图](#架构图) · [命令参考](REFERENCE.md) · [English](README.md)

## 同一份补丁，两种验收结果

上游修复把 `length(5, 2)` 的返回值从 `-3` 改成了 `0`。旧系统有个调用方，靠正负号判断区间方向。在[随仓库提供的 Java 示例](examples/strict/check.py)里，补丁完全相同，只改变旧版回归测试的覆盖范围。

| 验收依据 | 只检查普通区间 | 同时检查依赖方向的调用方 |
| --- | --- | --- |
| 上游新增断言 | 通过 | 通过 |
| 旧版回归测试 | 全部通过 | [`callersRelyOnDirection()`](examples/tests/SignedRangeTest.java) 失败 |
| 验收结论 | **PASS** · `FIX_EVIDENCE` | **HOLD** · `LEGACY_CONFLICT` |

报告会列出失败的具体用例。Agent 可以据此修改补丁。如果新旧版本对同一输入的要求确实冲突，就需要维护者决定旧分支应保留哪种行为。

## 行为契约与 API 映射

**GitHub 源码版功能。** 维护者可以把补丁应修复的行为和旧系统必须保留的行为写进同一份[契约](examples/behavior/range.json)。例如，反向区间的长度应归零，正常区间的长度仍按旧版计算。

1. Agent 或维护者提出具体输入和期望结果。运行 `backportx bind`，从上游和旧版的源码、测试快照推导 API 映射。这一步不读取候选补丁。
2. 维护者核对入口、参数和调用依据，单独保存审核过的映射摘要。存在歧义时停止自动映射。
3. `backportx verify` 重新核对映射。原有验收通过后，再追加 JUnit 或 pytest 用例。新增用例不能抵消原有测试失败。

[中英文使用说明](docs/behavior-contract.zh-CN.md) · [Java 和 Python 复演](examples/behavior/replay.py)

## 架构图

![Agent 交付原始补丁，BackportX 独立比对基线、候选版本和回滚结果，CI 读取退出码，维护者根据证据决定是否合并。](docs/architecture.zh-CN.png)

[查看矢量图](docs/architecture.zh-CN.svg) · [架构与源码对应关系](docs/architecture.md) · [严格验收流程](docs/verification.md)

## 安装与试用

要使用行为契约和自动映射，请按下方步骤从当前源码安装。PyPI 上的 [BackportX 0.2.0](https://pypi.org/project/backportx/0.2.0/) 提供独立验收门禁，支持用 [Kotlin/JVM 测试验收 Java 补丁](docs/verification.md#kotlin-tests-for-java-patches)和[异常修复契约](docs/verification.md#exception-recovery-and-the-required-check)。验收 Java 补丁可用 `python -m pip install "backportx==0.2.0"` 安装。使用 Agent 技能前请核对其锁定的 CLI 版本。

以下示例同时验证 Java 和 Python 补丁。在 macOS 或 Linux 上准备 Python 3.11 或 3.12、Git 和 JDK 17，进入仓库根目录执行。先审阅[示例代码](examples/strict/)，测试与构建脚本会以当前用户权限运行，请使用隔离环境。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[python-verify,behavior]' 'wheel==0.48.0'
backportx setup --download --coverage
backportx doctor --verify
python examples/strict/check.py --out out/strict
python examples/behavior/behavior.py examples/behavior/range.json
```

最后一条命令仅展示契约计划。执行 `python examples/behavior/discovery.py` 可以从生成映射到独立验收，跑完两种语言的示例。

对比 `out/strict/java/fixed-1.json` 和 `out/strict/java/conflict-1.json`。两份报告中的补丁哈希相同，第二份的 `legacy_regressions` 会列出依赖区间方向的用例。脚本成功表示验收结果符合预期，其中也包括应当拒绝的补丁。复跑请换用新的输出目录。

[离线安装](REFERENCE.md#first-run) · [全部预期结果](docs/verification.md#strict-sample-suite) · [Gson 实例](docs/gson.zh-CN.md) · [Java 补丁生成演示](examples/README.md)

## 独立验证已有补丁

让 Agent 基于未修改的维护分支生成一份生产代码补丁。参考制品、用例范围和验收配置由项目方维护。没有写进用例的业务约定，仍需熟悉旧系统的人确认。

| 项目 | 验收输入 |
| --- | --- |
| [Java](REFERENCE.md#external-patch-verification) | 上游修复前后、维护分支的源码快照或 Git 版本，旧版类路径、参考 JAR、JUnit 用例及覆盖率工具。Kotlin 测试还需提供可信编译器。 |
| [Python 预览版](docs/python-verify.md) | 三份源码快照、可信的纯 Python wheel 及 SHA-256、pytest 用例和固定版本的依赖。无需 JDK。 |

将测试分成上游修复前的对照用例（`control`）、修复后的目标用例（`focus`）和维护分支上的旧版回归用例（`legacy`）。按[输入说明](REFERENCE.md#snapshot-mode)准备 `verification.json`，在输入目录之外选一个新的输出路径。仅对可信代码授权执行测试。

```sh
backportx verify --patch change.patch --config verification.json \
  --out out/review --trust-tests --json
```

只验证 Java 时，安装命令可以简化为 `python -m pip install .`，仍需运行上面的 Java 工具安装步骤。验证 Python 时使用 [Python 配置](docs/python-verify.md#inputs)，加上 `--language python`。

| 退出码 | 门禁 | 处理方式 |
| --- | --- | --- |
| 0 | PASS | 核对 `accepted=true` 和补丁哈希，再审阅代码、执行下游 CI。 |
| 3 | HOLD | 查看 `verdict`、`legacy_regressions` 和 `blockers`，区分已观察到的回归和缺少的证据。 |
| 4 | HOLD | 查看 `reason`，补齐输入或修正环境后再运行。 |

完整证据保存在 `report.json`。即使异常修复契约已通过，缺少断言或回滚证据时，整份补丁仍会被暂缓。

**接入 CI 时**，由可信任务独立运行 Verify，用 `--require-patch-sha256` 锁定待审补丁，保留进程退出码，并在托管平台设为必需检查。Agent 的建议和外部提供的 JSON 都不能代替这次运行。BackportX 不会自动合并或发布。[CI 示例与权限边界](docs/verification.md#exception-recovery-and-the-required-check)

## 一条命令接入 Codex

在待维护仓库根目录执行，需要 Node.js 和 Git。请先查看 [Skill 内容](skills/java-backport-verification/SKILL.md)，备份已有的同名定制配置，避免被非交互安装覆盖。

```sh
npx --yes skills@1.13.1 add loserqing/BackportX -s java-backport-verification -a codex -p --copy -y --no-telemetry
```

核对 `.agents/skills/java-backport-verification/` 和 `skills-lock.json`。在已安装 CLI 并准备好可信输入的仓库中新开会话，可以这样交代任务。

> 按 verification.json 独立验收 change.patch。列出退出码、补丁哈希、旧版回归和缺失证据。将你的建议与工具结论分开报告，不要合并。

这条命令只安装 Skill。其他 Agent 可以直接调用同一套 CLI。[安装与移除](REFERENCE.md#agent-skill) · [桌面插件](docs/codex-plugin.md) · [隐私说明](PRIVACY.md)

## 验证结果与局限

一次本地 WorkBuddy 实验选取了两份 AssertJ 回移补丁，均重建出预期的 790 个顶层类。[第一份](https://github.com/assertj/assertj/commit/41ff02509327ffb5757156135991ed3bc041f979)通过了 Agent 自行编写的复现程序，Agent 建议合并。验证器发现迁移后的旧版测试无法编译，方法级回滚证据也不完整，保留了 HOLD。[第二份](https://github.com/assertj/assertj/commit/0cd10ee6e502ea10961413bd27f242817906a14b)消除了两处空指针异常，仍缺少断言级证据。**两份补丁都没有通过严格验收。**

另一组[维护者已合并的历史补丁](EVALUATION.md#independent-verification-of-maintainer-patches)共 6 份，其中 4 份连续两轮通过，6 个反例均被暂缓或拦截。这些小样本只反映特定补丁的验收表现，不能推算新项目的自动修复成功率。

## 可选的 Java 补丁生成

可用 [init](REFERENCE.md#prepare-a-verification-run) 准备输入，也可用 [port](REFERENCE.md#bring-a-change) 生成补丁草稿。[可选的模型辅助修复](HISTORY.md#联合语义修复)可能向外部模型发送选定代码，独立验收无需启用。生成草稿成功后，仍须单独验收。

[评估记录](EVALUATION.md) · [开发路线](ROADMAP.md) · [参与贡献](CONTRIBUTING.md) · [安全说明](SECURITY.md) · [第三方工具](THIRD_PARTY.md) · [Apache-2.0](LICENSE)
