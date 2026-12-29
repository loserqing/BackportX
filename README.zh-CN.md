# BackportX 中文使用说明

可用 `port --assess-only --verify env.json --trust-tests` 配合源码参数单独做[补丁适用性预检](HISTORY.md#补丁适用性与继承测试)。它不会调用模型，也不会把旧版已有的通过记录计入修复成功。

配合 `--semantic-assessment --target-coverage tools/evidence.json` 可对受信任源码执行[三版本语义预检](HISTORY.md#三版本语义预检)。

开发版 0.1.0a3.dev0 · [单模块历史构建、对照测试和版本迁移](HISTORY.md)。原评估表对应上一版。

BackportX 帮助维护旧版 Java 分支。给出上游修改前、修改后和旧版本三份生产源码，生成待审查的差异文件。默认在本机处理，源码目录保持不变。

使用可信验证配置和覆盖率清单时，可加 `--repair --offline-feedback` 尝试[离线行为修订](HISTORY.md#离线行为修订开发版可选)。若新旧测试对同一输入的要求冲突，工具可能直接停止并交由维护者判断。

联合修复沿用 `--repair --deepseek-agent`。初稿存在可定位的行为差异时，DeepSeek 可查询生产符号和调用关系、提出修改或停止。联合路径默认附带结构化反馈，最多四次请求、两份提案。缺失的回滚证据仍会阻止交付。详见[联合语义修复](HISTORY.md#联合语义修复)。

[English](README.md) · [英文架构图](docs/architecture.svg) · [评估结果](EVALUATION.md)

## 安装与试用

建议在 macOS 或 Linux 上使用 Python 3.11 以上版本、Git 和 JDK 17。在仓库根目录运行以下命令。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python tools/install_japicmp.py
backportx doctor
backportx port --before examples/before --after examples/after \
  --target examples/target --out out/draft
cat out/draft/candidate.patch
```

生成候选补丁可跳过 japicmp。执行 `--verify` 需要 JDK 17+ 和指定版本的 japicmp。安装脚本从 Maven Central 下载并校验 SHA-256。离线安装时，改用 `python tools/install_japicmp.py /路径/japicmp-0.23.1-jar-with-dependencies.jar`，或通过环境变量 `BACKPORTX_JAPICMP` 指定该文件。

如已有 Maven 本地仓库，可用 `backportx resolve` 锁定运行依赖。具体命令、部署 JVM 版本设置和验证范围见[历史构建协议](HISTORY.md#工具链与交付检查)。

示例会修正区间终点小于起点时的返回值，并保留旧版本独有的重载方法。每次执行请指定新的输出目录。输出包含候选补丁、变更计划和判定报告。

运行 `python examples/demo.py --download` 可下载并校验 JUnit Console 1.11.4，复现[三种判定](examples/README.md)。第一例修复通过，第二例破坏旧行为，第三例在修改前就满足目标测试。演示程序按预期结束时，只有第一例被验收。可用 `--junit junit.jar` 代替 `--download` 读取本地文件。

如已有 JUnit Platform Console standalone 1.11.4，也可以单独运行基础用例。

```sh
python examples/test_run.py /path/to/junit-platform-console-standalone-1.11.4.jar
```

## 接入自己的项目

- 将上游变更前后和目标旧版的生产源码分别提供给 before、after 和 target。支持 Java 目录和相对路径到源码字符串的 JSON。可重复使用 `--prerequisite PRE POST` 提供前置提交。查看 [API 映射和依赖说明](HISTORY.md#跨版本-api-映射和前置依赖)及输出的 `dependencies.json`。
- 在可信本地 Git 库内，可用 `--history REPO --upstream-base SHA --target-rev SHA` 自动定位缺失类型与前置提交。另可单独用 `--isolate-targets` 复测变更测试并逐个撤回方法体。两者均需 `--verify` 和 `--trust-tests`。详见[自动定位前置提交与独立验收](HISTORY.md#自动定位前置提交与独立验收)。
- 旧版测试类可用时，单独生成可复核的测试迁移补丁。指定 `--target-coverage tools/evidence.json` 后可区分未执行和执行后未体现差异。详见[测试迁移与用例有效性](HISTORY.md#测试迁移与用例有效性)。
- 加上 `--historical-acceptance --target-coverage tools/evidence.json` 启用[历史版本交付验收](HISTORY.md#历史版本交付验收)。额外门槛只能否决，不能豁免原始失败。
- 若测试仍缺生产方法，历史审计可生成独立的[生产 API 迁移补丁](HISTORY.md#跨版本生产-api-迁移)。仅覆盖同一字段的直接读取或有原调用方证据的取值提取。结果保存在 api-migration/ 中，始终保留复核。
- 与 Git 历史配合时，历史审计还会[自动验收前置依赖并重建测试编译环境](HISTORY.md#前置依赖自动验收与测试编译)。查看 `prerequisite.json` 的 qualified 和完整报告的 accepted。缺失的[测试辅助方法](HISTORY.md#测试辅助方法迁移)按 javac 解析的重载及传递依赖迁移。借用上游 API 编译的测试只作诊断。
- 追加 `--historical-audit` 可冻结[跨版本条件](HISTORY.md#跨版本条件提取)，对照参数、异常、返回值及历史默认行为。逐份候选查看 `conditions.json`。
- 在离线 classpath 验证中使用 `--repair`，可[按失败原因调整回移范围](HISTORY.md#按失败原因调整回移范围)并复验一次。详见 `repair.json`，未获双重验收通过的修订稿不会替换初稿。
- 也可选择 [GPT 提案](HISTORY.md#使用-gpt-提案)，通过已登录的 Codex CLI 使用 `--gpt-agent --model gpt-6.3-astra`。默认汇总反馈，追加 `--structured-feedback` 后报告行为变化类别。仅使用获准发送的生产代码。
- 如需处理初始方法体冲突和验收后的多方法修订，可选用[联合语义修复](HISTORY.md#联合语义修复)。在可信 classpath 验证中使用 `--repair --deepseek-agent --target-coverage tools/evidence.json`，自动开启历史审计。仅适用于允许外发的生产源码。查看 `initial/feasibility.json`、`semantic.json` 和最终 `report.json`。
- 对允许外发的代码，可用 `--deepseek-repair` 启用[初稿验收后的语义修订](HISTORY.md#deepseek-语义修订)。须设置 DEEPSEEK_API_KEY。每例最多一次请求，只生成方法体。依赖范围由本地 javac、Git 和撤销试验确定，仍须通过原有双重验收。
- 在此基础上追加 `--deepseek-feedback` 可启用[行为归因反馈修订](HISTORY.md#行为归因反馈修订)。仅对已定位的配套条件冲突追加一次模型提议，自动启用历史审计。修订后仍需满足全部验收要求。
- 使用 `--deepseek-repair --deepseek-strategies` 可启用[多策略组合修复](HISTORY.md#多策略组合修复)。DeepSeek 在 javac 核准的范围内组合输入条件和检查顺序，独立验收最多三份候选。前置依赖单独验收。
- 遇到冲突时，如需模型处理，经确认代码允许外发后，在环境中配置 DEEPSEEK_API_KEY 并加上 `--deepseek`。仅有冲突时才可能发送相关方法、类型信息、依赖线索和上游新增成员。不要把凭据写入仓库。
- 如需验证，先构建旧版，按[环境配置示例](REFERENCE.md#verify-against-a-legacy-environment)提供旧二进制、测试源码和依赖。增加 `--verify environment.json --trust-tests` 后将在本机执行 Java 代码。请在隔离环境中运行未经信任的项目。
- 只生成差异的 REVIEW 也会返回 0。自动化验收要求退出码为 0，且 report.json 中 accepted 为 true。已有功能修复对应 FIX_EVIDENCE，新增方法对应 API_EVIDENCE。详见[分类验收契约](HISTORY.md#两种验收契约)。运行异常消失、旧版原本就通过、旧版测试编译失败会分开记录。旧回归冲突时查看报告中的 checks.legacy.conflicts。
- 默认编译涉及的类，也可以启用旧版模块重建。[重载与间接断言](HISTORY.md#重载与间接断言)、[对象内容与重载依赖](HISTORY.md#对象内容与重载依赖)可能在隔离副本中重复执行指定的 JUnit 测试。整个工程的 Maven、Gradle 构建和下游兼容性仍需单独验证。不要直接部署补丁。

[测试记录及限制](EVALUATION.md) · [Apache-2.0 许可证](LICENSE)

### Java 工具链与可选验证

可设置 `"release": "auto"` 推断旧版编译目标，使用 Maven toolchains.xml 中的 JDK。已有功能默认追加同一测试字节码对照。可选 `--refactorings` 接入 RefactoringMiner，`--evidence` 运行 JaCoCo 和 PIT。启用 DeepSeek 后，生产编译诊断最多触发一次方法级纠正。详见[安装与运行说明](HISTORY.md#java-跨版本工具链)。

[跨版本语义与测试适配](HISTORY.md#跨版本语义与测试适配)说明泛型联合迁移、匿名实现、旧分支保留规则、重载复核和可选 ECJ 诊断。启用外部模型时，相关生产方法的片段也可能作为上下文发送。ECJ 部分执行结果仅供定位。

### 可选 Agent 模式

将 `--deepseek` 换成 `--deepseek-agent`，同时指定 `--verify config.json --trust-tests`。两种模式默认关闭深度思考，每次最多 6,500 个输出 token。按需追加 `--thinking`，启用 high 模式，默认每次最多 16,384。Agent 可检索三份生产源码中的相关方法，按本地编译和测试汇总反馈修订候选。最多 6 次请求，可能重复运行项目代码。调用方负责隔离环境。详见[预算、外发内容和验证范围](HISTORY.md#deepseek-深度思考与-agent-验证)。

### 验收与分流

在验证配置中用 `control` 提供本次上游修改前的测试文件列表，`focus` 对应修改后测试，`legacy` 对应旧版回归测试。可选 `"restore_fixtures": true` 在工作副本补齐测试引用的本地资源。查看 `report.json` 中的 `precision`、`next_step` 和 `readiness`。只有 `accepted` 表示通过原验收，所有结果均需审核后发布。详见[判读规则](HISTORY.md#精准验收与撤回验证)。
