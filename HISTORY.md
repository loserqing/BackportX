# 旧版重建与跨版本迁移

本地开发版 0.1.0a3.dev0。原有的局部编译模式保留。在传给 `--verify` 的 JSON 中加上 `rebuild`，启用单模块源码重建。所有路径相对该 JSON 文件。需要受信任的源码和测试，运行时使用 `--trust-tests`。

```json
{
  "classpath": ["lib/old.jar", "lib/junit-platform-console-standalone-1.11.4.jar"],
  "rebuild": {
    "module": "old-checkout",
    "reference": "lib/old.jar",
    "compile_classpath": []
  },
  "sources": ["old-checkout/src/test/java"],
  "legacy": ["old-checkout/src/test/java/demo/WindowTest.java"],
  "control": ["upstream-before/src/test/java/demo/WindowTest.java"],
  "focus": ["upstream-after/src/test/java/demo/WindowTest.java"]
}
```

1. 指定旧版源码模块和该版本的参考 JAR。项目另有依赖时，将生产编译依赖同时填入 classpath 和 compile_classpath。测试依赖单独放在 classpath。工具读取基础类文件的版本号，选择 javac --release。若明确指定的 release 与字节码不符，停止执行。JDK 17 可用于本次 Java 7 和 8 实验。
2. 参考 JAR 会从实际编译和运行路径移除。工具检查其他依赖是否重复携带目标顶层类，将 src/main/java 下的生产源码复制到独立目录，用参考 JAR 中的 Maven 版本信息展开 src/main/java-templates 中的 `${project.version}`。两次编译都检查参考顶层类是否缺失。输出中记录工具、源码、依赖摘要和排除项。编译采用 classpath 模式，跳过 module-info.java，不执行 Maven 插件、Gradle 任务和注解处理器。依赖仍需本地提供。
3. 在旧版运行旧测试 legacy、上游新测试 focus 和可选的上游改动前测试 control。若指定的类是抽象测试基类，会查找同包直接继承的具体测试类。旧回归不可用时停止。对于已有功能修复，专项全部通过且无跳过时记录 NO_DELTA 并停止。此时不调用模型，也不生成补丁。control 仅用来对照失败名称、类型与截断的报错信息，不能排除失败或改变通过标准。
4. 迁移时尝试按形参位置映射改名、保留旧版判断、替换能唯一定位的同层简单语句。跨作用域、命名冲突等情形可能需要复核。可选 DeepSeek 后备路径接收冲突方法、局部差异、相关声明和新增成员，以及旧版未声明的部分静态调用名。完整方法回复须逐项匹配旧声明，实际仅提取方法体。模型看不到验收结果。旧版 API 分析仅覆盖特定调用及显式类型名，不能代替 Java 编译器。
5. 查看 baseline/rebuild.json、baseline/result.json、plan.json、candidate/rebuild.json 和 report.json。生成前提前结束的任务只有相应阶段的文件。严格通过要求 report.json 中 accepted 为 true，且退出码为 0。

该模式验证指定测试与涉及类型的 API，不能代表全仓 CI。请在独立环境执行受信任的样本。CLI 不自带沙箱。

若上游新增方法，旧版可能根本编译不了新版测试。提供 control 后，可以在本源码目录执行 `python3 tools/compare.py /path/to/output`，查看原对照和候选间的新增测试、共同报错与其他失败。该工具只读已有输出。相同的报错信息不保证相同的根因，也不能抵扣失败。

## 两种验收契约

CLI 在执行测试前按上游源码变化生成 contract.json。两种契约都要求候选编译通过，受检的旧 API 保留，旧测试基线有效，候选旧测试无回归，用例与跳过状态稳定。REVIEW 仅表示生成差异，不算验收通过。工具不会自动发布。

- REPAIR 适用于修改既有实现。至少一个旧版断言失败在候选转为通过，专项整体通过。单纯运行异常消失和无可观察差异分别记录 RUNTIME_DELTA 和 NO_DELTA。
- NEW_API 适用于现有可见类型中纯新增的 public 或 protected 方法，也识别接口的隐式公开方法。用 javap 核查新签名，逐一核对实现与上游新增方法。旧版无法编译新测试时，编译诊断仅允许受支持的缺失方法或重载不适用信息。用候选编译出的同一份专项测试字节码再跑旧版，每个新增方法都需要独立的缺失方法证据和断言证据。新专项整体通过才可得到 API_EVIDENCE。
- 新增方法取证结果见 candidate/api-proof.json。证据完整但其他失败和对照特征一致时记 API_DRIFT_REVIEW，仍需人工复核。证据不足记 API_UNVERIFIED。混合修改或无法归类的变更保留复核，不按较宽条件放行。

## 重载与间接断言

假设同一个测试先后调用 count(int) 和 count(long)。旧版运行到第一处就可能因为缺少方法而退出，后一次调用是否得到验证仍是未知数。

1. 按声明类和方法名分组，对照新增 JVM 描述符和源码形参。处理显式导入、数组、可变参数和泛型参数擦除。多重载组必须存在唯一的一一对应关系，缺项、冲突及无法解析的泛型边界均保留复核。
2. 旧版运行出现精确匹配的 NoSuchMethodError、候选通过，且字节码能识别紧接的常用 JUnit 断言时，直接记录证据。带消息的断言和复杂链式写法可能进入下一步。
3. 对缺少直接证据的方法，分别在 candidate/checks 下建立临时副本，每次只改变一个方法的返回值，或清空一个 void 方法的实现。复用同一份专项测试字节码，观察原本通过的测试是否出现断言失败。崩溃、编译错误、跳过或测试集合变化不计入证据。
4. 同一条测试被先前的缺失调用阻断时，额外从候选 JAR 中提取定义该方法的 class，在独立副本中按 JVM 描述符移除唯一目标方法，用 javap 复查可见 API 差异并保留其余方法原有调用指令，再核对原测试是否报告该签名的 NoSuchMethodError。为排除环境漂移，获得间接证据后再跑一次未改动候选，核对结果与错误信息。
5. candidate/api-proof.json 的 descriptors、witnessed、probes、unverified 分别列出签名、用例、单项实验与待核对项。补丁文件、候选产物和原测试不会被这些实验覆盖。

使用 --verify 和 --trust-tests 才会运行以上检查。请使用隔离环境和可重复执行的测试。临时变体也会运行项目代码，可能产生外部副作用。当前上限为 8 个待补证方法，超过时转复核。每个方法最多增加三次专项运行（对象等值复制、改变内容、单独移除签名），另有一次整组原候选对照。任何一次变体都可能触发真实项目代码的副作用。只在隔离、可丢弃环境中运行。

## 对象内容与重载依赖

对于复杂对象，即便方法调用后紧跟 assertNotNull，也不能说明对象内容受到了检查。验证器在本地用 JDK 17 编译独立的 ValueProbe.java。历史模块继续使用配置中的目标版本。辅助类只在临时验证目录生效，不写入原项目和候选 JAR。

- 先复制返回对象中的一条路径，保持值不变。测试结果或错误信息发生变化，说明复制本身影响行为，停止取证。通过后再改变同一路径上第一个受支持的标量，观察断言是否失败。参数表达式只求值一次。崩溃、仅实例身份不同、跳过状态变化或测试集合变化都不能作为通过依据。
- 支持非空 Optional、数组、部分 JDK List 和 Map 值、公开 record，以及仅含公开 final 实例字段且具备唯一公开同名同类型构造参数的值类。后者要求保留参数名。以公开访问器和构造器重建，不写入原对象，不访问私有字段。访问器和构造器会再次执行。
- 最深 5 层，每个容器最多 128 项，遍历预算 256 个节点。空值、无法按声明类型重建的对象、不支持的包装、无可观察断言等可能需要复核。验证只说明特定用例依赖于某个返回值，不能证明所有字段或所有输入均正确。
- 互相引用的重载可能在源码删除一个声明后无法编译，也可能静默绑定到其他方法。当前只在编译后的临时副本里移除一个精确匹配的新方法，保留调用方字节码。原测试仍需命中该签名的 NoSuchMethodError 并独立给出断言证据。无法唯一确定目标、非普通方法或额外 API 变化时不放行。

查看 candidate/api-proof.json 中每个方法的 copy_stable、assertions、linkage、omission、control_stable 或 stop。运行 `python examples/test_values.py /path/to/junit-platform-console-standalone-1.11.4.jar` 可验证对象和依赖夹具。

## 分支差异与候选生成

在 `plan.json` 查看 `routes` 和 `notes`。本地生成候选仍须经过编译、旧版兼容性和上游行为验证。

- `guard-projection` 处理方法体合并失败时的局部提前返回或抛出异常。按语句和相邻上下文定位，保留旧版独有的循环体及初始化。旧版原本缺少的检查在上游仅移动位置时，不随新逻辑一起引入。请复核缺少的检查是否影响修复语义，以及调用者是否依赖原来的异常时机。
- `parameterized-constructor` 适用于单一私有无参构造器把内部取值移至静态工厂的情形。先用工厂实参和新形参重建上游构造器，要求标记序列与上游修改后一致。再对旧版做相同替换，保留原本的写入、初始化和分支特有的调用方式。多处构造、求值次数或相对次序不匹配时放弃该路径。该检查不证明副作用与其他语句的执行顺序等价。
- 上游原有的显式导入按实际迁移片段和上游成员共同引用的名称补充。上游本次新加的导入仍按原流程处理。完整 Java 名称解析由编译阶段校验。

## 跨版本 API 映射和前置依赖

`backportx port` 会先对齐参与变更的 Java 文件。对齐并识别成员后，查看输出目录的 `dependencies.json`。若过程提前结束，文件可能只含初始线索。此前置报告不能证明候选通过验证。

| 字段 | 使用方式 |
|---|---|
| api_gaps | 调用方、上游所需签名、旧版同名备选项、构造类型差异或缺失的类。arity_only 只代表参数个数吻合 |
| api_mapping | 查看采用的映射和依据。构造器内部保留的调用只对该上下文成立 |
| prerequisite_edges | 逐条查看调用方、提供方和依据，区分补丁已经提供的重载、需要引入的辅助方法与常量 |
| inferred | 来自提供的上游快照、随主补丁一起引入的成员。检查是否改变了公开接口 |
| graph | 通过 `--prerequisite PRE POST` 显式提供的候选提交中，实际选择的顺序、文件和依赖原因。各步骤的细节见 `plan.json` 的 steps |

例如两个前置提交都声明了同名方法，一个接收 int，另一个接收 long。若调用实参直接来自 int 形参，工具能选中精确签名。表达式结果未知时，多个不同提供方会触发复核。同类的静态辅助方法可递归追溯，最多自动引入四个辅助方法和八个符合限制的常量。循环、同等匹配或超出范围时需检查。默认只处理显式输入。指定 `--history` 后会查找本地提交，不会自动下载历史。

自动改名和参数换序仅覆盖受限的私有静态方法。要求基本类型、单一返回表达式、参数绑定可核对且旧版只有一个等价实现。实参包含副作用时不重排。若原方法改为直接委托给新增私有重载，工具还会检查参数转发，以及旧版语句在提取前后是否保留。额外调用和新增异常处理仍可能改变行为，须做回归验证。

普通 `--deepseek` 模式只参与本地无法合并的方法体冲突。启用 `--deepseek` 时会附带冲突方法的相关依赖线索。类型信息来自提供的源码范围，无法替代 javac 在完整类路径下的重载解析。模型无权选择额外的提交、改写验收条件或宣告通过。

## 工具链与交付检查

验证使用 JDK 17+。javac 解析重载和方法描述符，绑定记录保存在各阶段的 `*-javac/bindings.json`。仅生成补丁或环境不完整时，源码推断只用于候选规划。新增 API 验收仍需核对编译结果。japicmp 0.23.1 比较受影响类和内部类的公开及受保护 API，检查源码与二进制兼容性。安装方式见[快速开始](README.zh-CN.md)。无法可靠选定多版本 JAR 的类时停止。检查范围不包括整个下游生态。

### 可选的运行依赖锁

使用 Maven 3.9.x 自带的 Resolver 1.9.x。默认只读取本地仓库，可显式传入 `--online` 访问 Maven Central。以下示例要求仓库已有对应版本的 POM 和 JAR。

```bash
backportx resolve --maven-home /path/to/apache-maven-3.9.11 --repository "$HOME/.m2/repository" --out deps io.netty:netty-transport:4.1.107.Final
```

在同目录的验证配置中增加 `"classpath_lock": "deps/classpath.lock.json"`。锁文件包含运行依赖的本机绝对路径和 SHA-256，迁移缓存后需要重新生成。验证先核对摘要，将锁定的 JAR 放在 classpath 前面。测试框架和额外依赖仍填入 classpath。启用 rebuild 且未显式给出 compile_classpath 时，使用锁内除 reference 外的 JAR。此流程只解析固定坐标的运行依赖，未重建 Maven 插件、代码生成和多模块构建。

### 部署版本

`release` 控制生产代码编译目标，`target_jvm` 表示需要支持的最低部署 JVM 版本，两者都用整数。局部编译可按项目要求设置，例如 `"release": 7, "target_jvm": 7`。先确认所用 JDK 支持该目标。源码重建模式仍核对参考 JAR 的版本。测试运行在宿主 JDK 上，需要另行在目标 JVM 验证。

查看报告的 `compatibility.bytecode`。未声明部署版本且字节码版本升高时标记 JVM_REVIEW，超出声明的部署版本时标记 JVM_INCOMPATIBLE。两者均阻止通过，已有失败会保留原状态。原有字节码版本只用于比较，不能单独决定客户环境。

## Java 跨版本工具链

局部编译未提供 release 和 target_jvm 时默认按旧版本顶层类推断，也可明确写入 `"release": "auto"`。若给出明确的 release 则优先采用，混合目标或缺少原类时自动模式停止。宿主 JDK 运行测试。生产编译通过实际调用 javac 探测目标支持，先尝试宿主，再依次尝试 `jdk_homes` 列表和显式提供的 Maven toolchains.xml 中的绝对 jdkHome。这里只读取本地 JDK 目录，不解析 Maven 项目、插件或供应商匹配逻辑。配置必须可信，本机会执行其中的编译器。

```json
{
  "release": "auto",
  "jdk_homes": ["/opt/jdk-11"],
  "toolchains": "/path/to/toolchains.xml",
  "paired_tests": true
}
```

将需要的字段合并到原验证 JSON。典型组合为 JDK 17 运行测试，JDK 11 编译 Java 6 生产类。跨 JDK 使用实际生产编译器检查语法和符号，无法生成宿主辅助器的完整调用绑定时标记 COMPILED_WITHOUT_BINDINGS，依赖完整绑定的验收不能直接通过。见 toolchain.json。编译目标一致不能代替实际运行环境验证。

已有功能修复默认追加一次专项对照。JUnit Platform 的 XML 提供测试标识和异常，在候选环境复跑旧侧编译出的同一份专项测试字节码，原有独立编译的专项仍保留。两侧都能完成专项时执行对照。标识缺失、状态不同或无法完整运行会让原本通过的结果转入 PAIRED_REVIEW。paired 中记录持续失败、相同错误摘要、改善项和新旧测试预期可能冲突的同名项。冲突提示需要复核测试输入。显式关闭 paired_tests 会减少验证证据，应在运行前固定策略。

`--deepseek` 保持显式启用。验证模式下遇到未确认的旧 API、方法体未改变或生产编译诊断时，允许在原方法范围内追加一次纠正，最多两次模型请求。第二次请求包括上次模型草稿、诊断类别和可提取的符号名。测试源码、测试结果、工作目录和原始编译日志不作为纠正反馈。模型未给出有效实现则阻止自动通过。见 revisions.json 和 report.json。

### 可选工具安装

从已有 Maven 仓库离线准备以下锁文件。首次下载可在每个 resolve 命令显式加上 --online。MAVEN_HOME 指向 Maven 3.9.x。RefactoringMiner 的首次解析较慢。各输出目录要求不存在。

```sh
backportx resolve --maven-home "$MAVEN_HOME" --repository "$HOME/.m2/repository" --out miner com.github.tsantalis:refactoring-miner:3.0.11
backportx resolve --maven-home "$MAVEN_HOME" --repository "$HOME/.m2/repository" --out jac org.jacoco:org.jacoco.cli:0.8.13
backportx resolve --maven-home "$MAVEN_HOME" --repository "$HOME/.m2/repository" --out pit org.pitest:pitest-command-line:1.19.4 org.pitest:pitest-junit5-plugin:1.2.2
curl -fsSL https://repo.maven.apache.org/maven2/org/jacoco/org.jacoco.agent/0.8.13/org.jacoco.agent-0.8.13-runtime.jar -o jacocoagent.jar
```

同目录的 evidence.json 使用以下结构。工具锁、配置和 JDK 都必须来自可信来源。运行时校验锁中每个 JAR 的摘要和固定版本 JaCoCo agent 的 SHA-256。

```json
{"agent":"jacocoagent.jar","jacoco":"jac/classpath.lock.json","pit":"pit/classpath.lock.json"}
```

在 `port --verify environment.json --trust-tests` 的完整命令中分别选用以下参数。

- `--refactorings miner/classpath.lock.json` 对照上游修改前与旧版快照。报告在 refactoring/moves.json。范围限相关文件，旧版最多 500 个文件。仅在文件缺失、唯一同包映射、旧方法与上游改前词法一致并且上游变更仅涉及方法体时自动应用。复杂移动与签名变化保留复核。该选项不能与前置补丁目录同时使用。
- `--evidence evidence.json` 用于旧二进制局部编译模式，要求候选专项全绿。JaCoCo 复跑专项并核对测试结果，PIT 使用一个工作进程，需要本机环回通信。两者会再次执行项目代码。须使用隔离且可丢弃的测试环境。未完整执行时查看 SKIPPED、PARTIAL、NO_MUTATIONS 或 UNAVAILABLE。报告在 candidate/evidence/summary.json。分别统计整个受影响类和修改行，未映射到指令的行单列。只计算新侧变更行，纯删除不计入行覆盖。可选诊断不会提高验收等级，使用方需要按自己的交付要求检查证据。

## 跨版本语义与测试适配

候选生成只接收显式提供的源码、前置变更和公共编译上下文。旧版本中可能从未存在某项上游优化。将一次抽象辅助方法改名投射到旧版之前，会核对方法体差异和提供者。如果变化仅由同一标识符替换组成，旧版既不声明也不调用这两个辅助方法，允许保留该条独立路径，同时在 semantic_review 列明理由，阻止自动验收。这个决定只适用于仍有其它实际变更的候选。

- 对自引用泛型基类和直接子类，要求旧声明与上游改前一致，同时核对类型形参和父类实参。对于单个参数中引入的下界通配符，要求改动以外的声明与实现保持一致。候选仍由 javac、japicmp、原测试共同验证。二进制兼容时仍可能出现源码兼容问题。
- 对工厂返回的匿名实现，只允许在上下文一致且方法与本次新增抽象契约对应的情况下插入覆盖方法。旧版已有的成员保留。新增声明的注解与旧版导入重名时，使用上游全限定名。普通类型冲突仍然停止。
- 可选模型获得方法间关联信息、旧版独有的直接副作用、提前返回和清理逻辑。必要片段丢失、顺序变化或引入未知调用时拒绝该草稿。上游与旧版代码上下文可包含关联方法体片段。只对允许发送给外部模型的代码启用。单符号检查不能证明语义等价。
- 从编译器记录中对照相同调用表达式的实际绑定。见 candidate/overloads.json。发现重载目标变化时，原本可通过的候选转为 BINDING_REVIEW。缺少完整绑定时标记 UNAVAILABLE。生产与测试 JDK 不同时，使用生产 javac 同目录的 java 执行 Calls.java，沿用原 release 与 classpath。采集器最低支持 JDK 11。缺失启动器、符号或完整输出均不能证明稳定。不同表达式、动态分派和反射不在此项判断内。
- 若未提供旧测试清单，可在明确配置的历史测试源码根目录中查找同包的 ClassTest、ClassTests 或 TestClass。见 discovery.json。禁止把相同路径的上游测试当作旧版回归。抽象测试基类通过可识别的同包具体子类运行。多模块重名、间接继承与项目专有测试发现规则可能需要显式配置。

### 可选的测试编译诊断

如本地已安装 Eclipse ECJ 3.39.0，在验证 JSON 中指定 `"test_compiler": "/absolute/path/to/ecj-3.39.0.jar"`。仅接受校验摘要匹配的 JAR。可从 [Maven Central](https://repo.maven.apache.org/maven2/org/eclipse/jdt/ecj/3.39.0/) 准备。不启用时没有额外依赖。

局部编译模式下，如果候选侧 javac 编译上游专项失败，ECJ 以 -proceedOnError 对原始测试做辅助编译，同一批测试二进制分别运行在旧版和候选上。编译失败的方法可能在执行时直接抛出错误，未覆盖问题代码的测试也可能显示通过。报告见 candidate/test-diagnostic/summary.json。诊断始终保留原始失败，不删断言，不提高验收等级。会重复执行测试，请使用受信任、隔离、可丢弃的环境。

## DeepSeek 深度思考与 Agent 验证

默认离线。两种模式互斥，均需在进程环境中配置 DEEPSEEK_API_KEY。仅用于获准外发的生产源码。模型默认 deepseek-v4-pro，两种模式默认关闭思考，temperature=0，每次最多 6,500 个输出 token。显式加 `--thinking` 时设置 reasoning_effort=high，默认单次上限 16,384，包含推理开销。只记录返回的用量、是否有推理内容等元数据，不保存推理文本。

- `--deepseek` 延续方法体冲突后备流程，最多 2 次请求。无冲突时不调用。生产编译诊断可以触发一次修订。模型看不到验收结果。
- `--deepseek-agent --verify config.json --trust-tests` 开启探索，单个任务上限 6 次请求、累计 49,152 个输出 token。可用 `--agent-max-tokens 32768` 单独提高每次上限（接受 1,024 至 32,768），总上限保持不变。请求因长度截断时丢弃不完整回复，保留已有候选及 finish=length 记录。模型可以按符号查询上游变更前后及目标版本已对齐的生产方法，提出指定方法的完整方法体，或停止。每轮通过 JSON 选择动作。模型不能提供命令、文件路径、验收条件或测试内容。模型服务请求的套接字超时为 240 秒。
- 方法体无法自动合并时直接发起探索。对于已完成参数映射、语句映射、分支迁移或三方合并的候选，先在本地预验。只有专项仍需修改、编译错误或调用绑定变化等情况才考虑重写。旧行为冲突、已确认的历史失败和不稳定测试优先交给相应环节复核。其他路径保留原有处理，包括不支持的类型移动、缺少前置提交等阻塞。已有行为的专项在旧版已全部通过时仍按原约定停止。
- 工具返回生产方法片段、编译诊断类别、符号、验收状态和两组测试的汇总数量。测试代码、测试名、原始日志、期望值和官方答案均不进入请求。模型接触过汇总反馈，最终复跑使用相同的测试，不能称作独立留出集。请在交付前另备未参与反馈的回归集。
- 每次合法新候选在独立目录验证，用文件路径和 Java 词法单元去重，只改注释或排版不会触发重复构建。产物仍按原始字节计算摘要。CLI 重新验证所选候选并执行原有验收规则。查看 agent/events.json、agent/轮次/feedback.json、最终 candidate.patch 与 report.json。未通过的候选仅供人工检查。确认输入环境可重复执行后再使用，建议一次性构建环境，仅模型客户端获准出网，Java 子进程应在隔离环境中运行。

## 精准验收与撤回验证

验证配置中，legacy 指向原始旧版测试，control 指向上游变更前的完整测试文件，focus 指向变更后的文件。只提供获准在本地执行的测试。下面的示例还需配合原有 classpath、sources、测试框架与编译配置。

```json
{
  "control": ["pre/src/test/java/example/RangeTest.java"],
  "focus": ["post/src/test/java/example/RangeTest.java"],
  "legacy": ["old/src/test/java/example/RangeTest.java"],
  "restore_fixtures": true
}
```

1. 编译预检。javac 在目标类路径分析上游变更。对新增公开方法签名和变化的继承声明，联合源码文件、行和缺失类型名检查。若缺失且没有显式前置补丁，模型模式停止。已提供前置补丁不代表依赖已满足，仍需实际编译。旧测试基线失效或现有行为没有可观察差异时，模型模式也会提前退出。纯离线模式保留候选生成诊断。
2. 环境。显式启用 restore_fixtures 后按测试中的相对 class 文件引用，从可信测试目录解析唯一的 Java 源码，同批编译但不追加测试选择器。只有单一来源且测试显式引用 src/test/java 时才复制该树。不会取消网络隔离、丢弃断言或生成模拟依赖。缺失或歧义仍需复核。该选项会复制文件并增加编译内容，只提供专用测试根目录。
3. 在运行前用原有 Java 语法树记录新增或变更的测试方法，见 baseline/target-tests.json。结合 JUnit 唯一标识和每项结果，对旧版与候选分别跑 control、focus、legacy。同一份 focus 字节码再在候选上复跑。若目标有改善，撤掉候选覆盖包，在新 JVM 中重放旧版并核对测试身份、结果、异常类型和完整消息摘要。测试输入在验证期间需要保持不变。
4. `TARGET_ASSERTIONS_FIXED` 表示被识别的目标测试全部通过，有断言失败转成功，其他仍失败的项目限定为修改前后未改变且在多组执行中表现相同的测试。历史失败并不等于与变更必然无关。`TARGET_RUNTIME_RECOVERY` 含运行异常转成功，仍需查明异常。`TARGET_WITH_CONFLICT` 表示旧版回归或原有上游期望被破坏。证据不完整、测试缺少或跳过、方法匹配不唯一、撤回不可复现时保留复核。撤回不一致可以否决原通过项。任何精准验收标记均不能单独提升严格验收结果。
5. next_step 表示建议优先处理的工作。针对已有方法的证据不外推至新增 API、混合变更和编译不完整的测试。没有 control 时仍可按原验收规则运行。测试名称动态生成、辅助函数间接改变行为、非确定性异常消息都可能使精准归因不足。新进程复跑未覆盖的业务行为仍需用户提供独立契约。


## 自动定位前置提交与独立验收

适用于可信 Java 项目的 classpath 验证。提前准备本地 Git 历史、旧版制品和测试环境。请在隔离环境里执行，历史模式会编译与执行本地历史中的代码和测试辅助类。主补丁的输入仍为已有文件的修改。before 和 target 中本次变更的文件必须与两个提交的路径和内容完全匹配。使用仓库相对路径，传入完整提交 ID。上限取主补丁的上游父提交，旧版需为其祖先。

```sh
backportx port --before before.json --after after.json --target target.json \
  --history /path/to/local-repo --upstream-base "$BEFORE_SHA" --target-rev "$OLD_SHA" \
  --verify config.json --trust-tests --out result
```

1. 先解析 control 与 focus 测试的源码差异，将变更方法、方法摘要、断言表达式和新增调用保存于 `baseline/target-tests.json`。断言识别是启发式的，实际执行保留目标测试方法原文。
2. 当 javac 在新增 API 签名或变化的继承声明中确认缺失类型时，从主补丁的三方合并结果出发，逐轮编译。按显式导入、同包类型和外层类的父类链解析来源。Git 搜索声明首次出现的变更，同时核对父提交与子提交。对直接引用的无参方法，可单独迁移经验证的 protected 到 public 修改，要求方法其余词法内容一致。
3. 只取命中的生产文件和相关声明。新接口可排除未引用的默认方法。对已有类沿用旧实现，冲突时只在受限条件下投影。逐文件撤回并复编，仍可编译则移除并重新检查。仅当剩余每次撤回都在消费方重现相应的缺类型、泛型参数个数或可见性错误，才记为 `FILE_MINIMAL`。它描述当前候选的单文件删除结果，不保证全局最优、每个成员必要或语义等价。
4. 查阅 `history/plan.json` 的提交、消费方、排除项和撤回编号。每轮编译日志位于同目录下的相应子目录。新增类型与旧 classpath 同名时停止。japicmp 比较时保留新增类型。对触及的旧类，按包名和类名约定补跑可找到的历史测试，见 `report.json` 中的 provider_tests。
5. 历史模式会附带独立诊断。无历史库时也可只加 `--isolate-targets`。要求成对提供 control 和 focus。保留生命周期方法、字段、辅助逻辑与原始目标断言，隔离其他带测试注解的方法。历史模式可从上游修改前快照补齐显式导入或同包且旧版缺失的测试辅助类，仅用于隔离和迁移诊断。复用同一套测试字节码，比较完整候选、撤回主补丁和再次加载完整候选。历史模式撤回时保留前置文件，普通模式恢复旧版。最多对 8 个已有方法分别还原旧方法体，保留候选 API，再重复测试。见 `intent/result.json` 中的 outcomes 与 body_checks。

`TARGET_ASSERTION_DELTA` 表示撤回后断言失败，`TARGET_RUNTIME_DELTA` 表示撤回触发运行时错误，例如找不到新增方法。`NO_TARGET_DELTA` 表示当前测试未区分两种实现。隔离测试不替代完整测试，不增加严格通过。默认对前置迁移保留人工复核，开启历史审计后的判定见[前置依赖自动验收与测试编译](#前置依赖自动验收与测试编译)。readiness 记录迁移前状态，下一步以 report 的 next_step 为准。

每次最多增加 8 个提供方文件。分叉历史、路径重命名、多义来源、不相关编译错误、超出范围的签名变化等可能停止或无法迁移。自动历史模式与显式前置目录、重构映射、模型、附加覆盖分析和模块 rebuild 分开使用。普通验证的默认流程不查询 Git 历史。


## 测试迁移与用例有效性

使用 `--history` 或 `--isolate-targets` 时，工具在原有严格验收完成后额外执行测试迁移。要区分方法未执行和方法执行后测试未体现差异，可以加 `--target-coverage`，该选项自动开启隔离测试。

```sh
backportx port --before before.json --after after.json --target target.json \
  --verify config.json --trust-tests --target-coverage tools/evidence.json --out result
```

沿用 JaCoCo 的工具清单，目标覆盖只读取 agent 与 jacoco 两项。agent 为已固定摘要的 JaCoCo 0.8.13 运行时，jacoco 指向由 Maven Resolver 生成的 CLI 依赖锁。该选项不需要运行 PIT。工具缺失、摘要错误或重跑结果不一致时不报告为零覆盖。未配置时依然能运行撤回试验。

```json
{"agent":"jacocoagent.jar","jacoco":"jac/classpath.lock.json"}
```

**测试侧迁移**　准备同一项目的旧版 legacy、旧测试目录 sources 和上游变更前后的 control、focus。工具按类名和签名将冻结的目标测试放入旧版测试类副本，保留历史初始化、辅助方法和无关回归。旧版同名方法与改前定义冲突时停止投影。跟随本地字段、方法、嵌套类型的引用补齐声明和具体导入。显式提供可信 Git 历史时，按 javac 缺失类诊断从修改前快照的同模块 src/test/java 补齐缺失辅助类，最多追加六轮。不会用新版类覆盖已存在的旧测试类。

查看 `intent/migration.json`。TARGETS_AND_LEGACY_PASS 要求目标测试实例通过、旧版基线可用、旧用例清单与无关用例结果保持一致，并且目标实例与隔离运行相符。测试在候选、旧版和候选复跑之间使用同一份字节码。能唯一确定测试根目录时会输出 `intent/migration/tests.patch`，相对于旧测试源码根目录，在该目录的副本中用 git apply --check 检查。生产补丁仍单独保存。缺旧版测试类时，若有变更前的相同测试方法，可得到 CONTROL_ONLY。只有上游改前对照，不能补作历史基线。

**有效性**　查看 `intent/effectiveness.json`。tests 按 JUnit 实例列出支持的判断，methods 按具体方法列出证据，review 给出待核对的改动。JaCoCo 用类、方法名和 javac 的 JVM 描述符匹配重载。执行情况是整组目标测试的统计，具体实例的归因来自逐方法撤回，不将整组覆盖分摊到每个实例。

| 记录 | 如何处理 |
|---|---|
| ASSERTION_SENSITIVE | 保留 API 恢复旧实现后，两次运行都在对应目标测试的调用栈看到断言失败。仅支持该行为差异 |
| NOT_EXERCISED | 目标测试未执行该方法。先检查是否需要另一条调用路径 |
| EXECUTED_NO_DIFFERENCE | 已执行，但旧实现也能通过。核对输入、断言和改动是否属于修复范围 |
| API_LINK_ONLY | 旧版缺少精确匹配的方法。补查新增 API 的返回值、状态或异常约定 |
| NO_OBSERVED_DIFFERENCE | 测试在当前对照下保持通过，可作回归保护，不能单独证明修复 |
| NO_DELTA_COVERAGE_UNKNOWN | 缺覆盖证据。检查工具清单或运行环境 |

本次迁移仅覆盖 classpath 验证及可映射的 JUnit 测试。动态用例、复杂扩展、跨模块资源、通配导入、重命名或依赖新版生产行为的旧辅助类可能需要复核。目标方法体与断言保持原文，辅助依赖按语法引用选取，仍需审查绑定和作用域。两份诊断均无法把缺基线、原始套件编译失败或历史失败自动改成严格通过。

## 历史版本交付验收

在受信的 classpath 验证中，给现有 port 命令加 `--historical-acceptance`。它会启用隔离测试，沿用原严格验收并增加否决条件。未指定该选项的运行保持原口径。指定 `--target-coverage` 提供上一节的 JaCoCo 清单。未提供清单仍可运行，但缺方法覆盖时不能通过。旧版测试、改前上游测试和改后上游测试分别在验证配置中用 legacy、control、focus 提供。

```sh
backportx port --before before.json --after after.json --target target.json \
  --verify config.json --trust-tests --historical-acceptance \
  --target-coverage tools/evidence.json --out result
```

- 生成候选前，`acceptance/frozen.json` 保存政策版本、输入与环境摘要、契约、变更测试计划、旧版测试清单和首次复跑稳定性。旧测试字节码在旧版和候选上复用。旧版自身回归必须全绿，三套测试均须有结果且不允许跳过。缺少套件、复跑不稳和实例变动均会阻断。
- 改前、改后两套上游测试分别在旧版、候选上运行。非目标方法源码未变且四格的 JUnit 身份、断言失败类型和完整消息摘要一致，才列入 existing_failures。相同症状仍可能存在不同原因，工具不自动豁免。新增失败、运行错误和发生变化的失败会单独处理。
- 对既有方法的修复，要求完整套件同字节码复测与撤回、方法执行证据、旧版测试迁移及逐方法撤回。逐方法试验既在隔离测试上执行，也在迁移后的历史测试类里执行。两处均需重复复现相同测试、异常和相对断言位置，且每个方法至少有一个对应的完整套件修复实例。链接成功或非零覆盖不能代替断言。
- v1 重点支持既有方法修复。新增 API、混合改动、未经独立验证的前置迁移、签名无法对齐或缺少可靠测试位置等情况保留阻塞或复核。没有足够证据时不会推断成功。该模式不支持模块 rebuild。

最终以 `report.json` 的 accepted 与退出码为准。原判定保存在 historical_acceptance.original。详见 `acceptance/decision.json` 的 comparison、body_replay、unsupported、blockers 与 conflicts。预检或生成提前停止时可能只有 report.json。版本号 historical-v1。所有非通过结果均不得交付，release 始终保持 false。

| 判断 | 意义 |
|---|---|
| VERIFIED | 原始严格通过，附加条件也满足 |
| REJECTED | 出现可复现回归或调用绑定冲突 |
| INCOMPLETE | 验证范围、环境或方法证据有缺口。可同时存在已有失败 |
| REVIEW_EXISTING_FAILURES | 其余条件满足，但完整上游套件仍有一致的历史失败，需要复核 |
| STRICT_BLOCKED | 原始严格门槛未通过 |

当原始严格验收通过而新条件未满足时，顶层状态为 HISTORICAL_REVIEW，退出码 3。原先已失败的任务保持其失败状态，附加判断不覆盖原始阻塞原因。

## 按失败原因调整回移范围

在受信任的 classpath 验证命令上加 `--repair` 可启用一次离线修订。它自动启用历史验收与独立目标回放。沿用原来的 `--before`、`--after`、`--target`、`--verify`、`--trust-tests` 和新的输出目录。建议提供 `--target-coverage`。涉及历史依赖时同时提供 `--history`、`--target-rev` 与 `--upstream-base`，后者必须固定在主改动之前。当前不能组合 rebuild、模型、外部前置补丁、重构映射或 PIT。

- 旧类的受保护方法因前置迁移放宽为公开，且只有一个新增嵌套子类的外部调用需要访问时，尝试把转发留在该子类内部。原类的回归测试仍然保留。
- 已有方法的目标测试在成对验证中持续失败时，按唯一语句上下文补入上游参数检查。若 javac 报缺少静态方法，沿 Git 历史核对唯一引入提交。只有旧版、初稿及复跑在同一目标测试、同一异常和同一生产栈位置重合时，才考虑迁入同一提交中直接使用该方法的一处条件变更。移除依赖再编译只能证明文件级依赖，配套条件仍需行为复核。
- 基线不可用、仅有旧失败、覆盖不足或回归冲突时保留证据。代码位置、签名或历史不唯一时拒绝对应变更。不会循环重试或自动编辑验收用例。

`repair.json` 记录分流、尝试次数、依赖文件增减、两轮独立目标结果及最终选择。`initial/` 和可选的 `revision/` 分开保存完整报告，修订沿用 initial 下的原始基线和冻结契约。独立目标通过仅作诊断。修订必须通过原始严格验收与历史验收，且不得丢失原有前置类测试。未通过时顶层 candidate.patch 仍为初稿，查看 report.json 的 accepted 和退出码再决定是否采用。不会自动应用补丁或发布。

## DeepSeek 语义修订

使用 `--deepseek-repair` 可在旧版 classpath 验证的初稿失败后单独请求一次模型方案。它隐含 `--repair`、历史验收和目标回放，初稿仍由离线引擎生成。只对允许外发的生产代码启用，通过环境变量 DEEPSEEK_API_KEY 提供密钥。与 `--deepseek` 互斥。与 `--deepseek-agent` 一起使用时进入[联合语义修复](#联合语义修复)。当前模式默认 deepseek-v4-pro，关闭深度思考，单次最多 6,500 个输出 token。可用 `--model` 指定其他兼容型号。

- 实际发给模型的内容包括当前方法的上游变更、新旧实现、初稿、相关方法签名、需要保留的旧行为、状态和汇总计数。不主动附加测试、断言、原始日志、官方回移或 Git 历史。源文件内可能有敏感注释或字符串，启用前须核实外发范围。
- 仅在一个既有方法仍有可重复的目标失败时请求语义方案。模型只能提交一个完整方法体或放弃。多余字段、签名变化、无效修改和旧版行为约束冲突会被拒绝。访问权限收缩由本地结构分析和 javac 完成，无需模型。依赖范围由本地编译诊断、Git 历史和撤销试验决定。
- `repair.json` 的 planner 记录模型、请求和响应摘要、调用次数及修订状态。VERIFIED_ATTEMPT 表示已运行验收，交付结果仍看 report.json 的 accepted。拒答、错误、超出范围或验证失败时不自动切换策略。上游程序、构建和测试会在本地执行，请使用隔离环境和受信任的输入。


## 修订依赖如何确定

离线和模型修订共用相同流程。先编译主方法的候选变更，编译通过时不额外复制依赖。若 javac 提示缺少静态方法，解析旧分支已有类型，限定在旧提交到主变更父版之间，查找唯一引入点。只接受自引入后实现未变的公开静态方法。每个提供方文件都要单独撤掉复编，确认原缺失符号重新出现。额外类型、无法确定的重载、同文件多个不同缺失方法、需要继续引入依赖的情形均停止复核。一次修订最多接受四个不同文件中的直接静态方法。

同一历史提交中的配套条件，仅在旧版、初稿和初稿复跑有相同目标异常及位置，且前后方法结构吻合、仅一处条件变化并调用该辅助方法时才进入对照。使用相同旧版 classpath 和冻结的焦点测试字节码，对保留和去掉该条件分别运行两次。只有对应异常消失且其他结果不变才保留，效果相同时删除，多处配套变化或结果冲突时停止。证据保存在 `revision/history/plan.json` 的 providers、trials 和 guard_probe 下。依赖证据不替代最终历史验收，前置变更须另行通过依赖专项和完整历史审计。

## 历史环境与专项回归

在原有的 classpath 模式下追加 `--historical-audit --target-coverage tools/evidence.json`，同时保留 `--verify <配置文件> --trust-tests`。这会启用历史验收，增加执行受信任测试的范围。支持与 `--repair` 或 `--deepseek-repair` 配合使用。默认关闭。显式的生产源码 `rebuild` 模式与这条双基线对照路径分开使用。

- 将原模块的 `src/test/java` 放入配置的 `sources`，保留同一模块的 `src/main/java`。classpath 要有唯一匹配的旧 JAR、JUnit 和已准备好的依赖。工具检查目标文件逐字节一致性，复用历史构建器按旧 JAR 的字节码版本离线编译，核对顶层类清单并锁定产物。实际运行使用已配置的 JDK。没有自动恢复历史操作系统、构建插件、数据库或外部服务。
- 原 JAR 与重建产物分别运行同一份测试字节码。另在原 JAR 上叠加仅含前置变更的产物、完整候选，逐实例比对两次运行的身份、结果、异常类型和消息摘要。没有前置层时复用原版结果，见 `dependencies_only`。多个层次同时改变时不强行归为单一原因。编译失败只报告可解析的 javac 符号名，不能据此判断行为。
- 对前置类以及缺原回归套件的目标类，先找同包同名测试，再找同包测试方法体内的标识符引用。后者只提供线索。通过 javac 描述符和 JaCoCo 检查修改方法是否执行。找不到旧类、测试缺失、结果不稳定、覆盖不足均需复核。遇到配套条件时额外比较保留主修复的两种版本，见 `guard_probe`。
- 查看首轮的 `historical-environment/environment.json` 及每个候选的 `audit/report.json`。原测试在 `suites`，补充测试在 `regression`。审计状态 MATCH 表示这层没有新增阻断，原有失败仍由原验收处理。REVIEW 表示证据不足或变化待查。REGRESSION 表示观察到回归或被最终变更抵消的依赖差异。最终结果以顶层 `report.json` 的 `accepted` 为准。补充证据不能抵消已有失败。

## 行为归因反馈修订

在可信 classpath 验证、固定 Git 历史和覆盖工具就绪后，可为 `port` 命令追加以下选项。默认不开启。仅对允许向外部模型提供生产代码的项目使用。

```sh
--deepseek-repair --deepseek-feedback --target-coverage tools/evidence.json
```

该选项启用 `--historical-audit`，在常规方法体提议之外最多再调用一次 DeepSeek。仅当第一轮修改涉及同一项可单独撤销的配套条件，且它同时恢复目标行为、破坏旧版行为，才进入反馈修订。守卫定位、编译、测试重放、依赖必要性和验收继续由本地工具负责。测试编译失败、原环境不一致、没有稳定回归证据或无法定位的情况不请求反馈。

第二次请求包含生产调用方、辅助方法、条件所在方法、两版检查片段，以及变化的数量和方向。不会传入测试源码、测试名、JUnit 输出、异常原文或本地路径。本地通过 Tree-sitter 读取生产调用方抛出异常前的输入检查，按原顺序合并条件，展开局部变量，仅对同名、同声明类型的参数尝试迁移。遇到赋值、分支歧义或无法还原的依赖时停止，遇到提前返回只保留此前的检查。模型只能选择一个候选条件编号或放弃。主机将新旧检查放到两个分支中，保留原有语句，不允许改变其他方法、引入额外依赖或修改测试。通过 Java 语法树检查作用范围，通过 javac 核实新增表达式内的调用绑定。已有 getter 也可能有副作用，观察到的测试结果不能证明表达式对所有输入都正确。

产物保存在 `initial/`、`revision/` 和有反馈时的 `feedback/`。查看 `repair.json` 的 `feedback` 字段。NOT_ROUTED 表示证据不足，UNAVAILABLE 表示请求不可用，ABSTAINED 表示模型弃权，REJECTED 表示提议未通过局部检查，VERIFIED_ATTEMPT 表示已执行完整验证。分别核对 `evidence_preserved`、`targets_preserved`、`legacy_restored`。三者均为真也不代表通过。前置依赖专项、完整审计和原验收条件均须通过。以顶层 `report.json` 的 `accepted` 和 `repair.selected` 为准。

## 跨版本条件提取

`--historical-audit` 自动开启本地源码比对。引擎使用 Tree-sitter Java 读取生产代码，调用方与构造函数的绑定优先取已生成的 javac 结果。无需额外服务。修订流程会在初稿生成前保存 `initial/conditions-frozen.json`，单次运行则保存在输出根目录。每份候选都生成 `conditions.json`。摘要中的 counts 汇总上游改前、改后、旧版及候选的记录，包含重复项，不能当作唯一约束数量。

| 类别 | 直接提取的证据 |
|---|---|
| parameter | 参数注解、空值检查、依赖参数及直线局部变量的分支条件 |
| exception | 声明、显式抛出、捕获、重抛、异常作为构造参数、检查的相对顺序 |
| return | 声明类型、注解、返回表达式、参数原样返回、实际构造器与调用签名 |
| default | 空值或零值路径、常量、委托参数、捕获后的返回、三元表达式及 switch 默认分支 |

在反馈阶段，候选条件须能回指调用方对应的参数检查和退出方式。遇到提前返回时，只有未走该返回分支的输入才继续参与后续检查。表达式仍受原有语法、作用域和 javac 绑定限制。模型只能选择已通过限制的选项。详见 `repair.json` 中 feedback.option_evidence。

以相同方法标识比对上游新增的结构和旧版仍应保留的结构。新迁入的辅助方法单独记录，缺少完整上游对照时不推断其来源。UNMATCHED 表示未找到相同源码结构，CONTEXT_CHANGED 表示表达式相同但所在分支不同。EXCEPTION_ORDER_CHANGED 提醒复核异常检查顺序。similarity 中的 ARGUMENT_POSITION 表示按参数位置和声明类型对齐后相似，LITERAL_TEXT 表示合并相邻普通字符串后文本相同。两者不参与放行判定。缺项只会增加复核要求，不能取消其他阻断。没有缺项也不代表语义等价。

条件描述反映局部语法。常量参数和空值分支只是可能的默认行为。不同的字符串拼接、参数名变化或等价改写可能触发复核。limits 记录循环、嵌套类型、延迟执行等分析边界。未推导跨方法隐式异常、完整路径可达性或注解的运行时保障。

## 多策略组合修复

在原有的可信验证、指定 Git 历史和覆盖工具配置下，将单选参数换为 `--deepseek-repair --deepseek-strategies`。组合模式自动启用历史审计。仅适用于允许将相关生产代码提供给 DeepSeek 的项目。默认关闭。整次运行至多请求两次，一次提出方法体，一次提名组合。第二次请求只含生产片段、上游与历史约束、允许的组合、汇总变化数量。不会提交测试名、测试代码、原始错误或日志。

适用条件沿用历史反馈修订。主修复已恢复目标，前置依赖中能通过单独撤销定位到一处同时破坏旧行为的检查。其他类型的失败暂不进入组合模式。

1. 从调用方检查中依次取最多四个条件前缀。输入满足前缀时执行新版检查。对前缀以外的输入，可以只执行旧检查，或按旧版优先、新版优先的顺序执行两套检查。前一项抛出异常时后一项不会执行。
2. 先在本地构造组合，核对只改到指定方法，两版检查正文保留。双检查拒绝显式赋值、更新、循环、提前返回等结构。javac 核对表达式和方法绑定。已有调用仍可能有副作用，这些检查不构成纯函数证明。
3. 模型只可从编译通过的组合中提名最多三个，或弃权。未知编号、重复项、自由代码或越界输出会使整批提名失效。每一项从同一份修订稿独立生成，先复核绑定、配套检查必要性和依赖撤销，再按原流程验收。局部拒绝的方案不计为完整验证。
4. 在 `repair.json` 的 `strategies` 下查看 preflight、plans、results 和 eligible。各份结果保存在 `strategy-N/`。策略顺序不代表验收排名。零份或多份合格时不自动选择。唯一的合格方案也须满足原严格验收、历史验收、源码条件和专项回归。前置依赖证据不足或其他行为差异尚未解释时保留复核。

交付以顶层 `report.json` 的 accepted 和 repair.selected 为准。strategy-N 目录中存在补丁文件，不代表该方案通过。


## 前置依赖自动验收与测试编译

使用本地可信的 Git 历史、classpath 配置和原有 `--history` 参数，追加 `--historical-audit --target-coverage tools/evidence.json`。该模式会编译并运行来自固定提交的测试辅助代码，须明确启用 `--trust-tests`。无需模型。未开启审计时仍保留前置迁移复核。

### 如何读验收结果

每份含 Git 前置迁移的已编译候选都有 `prerequisite.json`。逐文件撤回须在预期调用方产生对应符号错误。单独构建的依赖源码必须与候选一致，旧文件须与目标提交一致。回退方法编辑后还残留其他语法变化、文件为新增类型、旧文件需恢复或旧声明已改时均保留复核。

先按约定名称查旧测试，找不到时再查同包引用。旧库和候选直接跑一轮，另在旧库、重建版、单独依赖和完整候选四个环境各运行两次。JUnit 实例标识与结果逐条核对，要求全部通过。按 javac 描述符与 JaCoCo 核对每个变化方法的执行情况。有配套条件时还须复核撤回实验和旧测试差异。

- REGRESSION 表示发现前置回归。REVIEW 表示证据不足或超出支持范围。
- LOCAL_MATCH 表示前置专项一致。只有全部历史审计无阻塞时，qualified 才能为真，历史验收才可解除 prerequisite_review 这一项。仍须独立满足原始严格验收、历史契约、目标断言、撤回验证和源码条件。以最终 `report.json` 的 accepted 为准。

### 完整测试的编译与执行

1. `fixture-probe/report.json` 记录原生编译预检。复用 javac 报错和测试依赖解析，按需从上游变更前提交补充旧版不存在的测试辅助类，不覆盖已有源码或生产类。对已有测试类中缺少的方法，执行[测试辅助方法迁移](#测试辅助方法迁移)。能用旧版依赖编译的辅助类会随原测试一起冻结，再走正常验收。
2. 原生编译仍失败时，`fixture-replay/frozen.json` 记录诊断。仅支持可唯一定位的常规单模块目录。Git 批量读取固定提交的 Java 文件，叠加提供的上游改后生产源码。只在编译阶段使用该版本的 API 和测试源码路径。生产文件 UTF-8 解码失败时仅在诊断副本中使用 Latin-1 单字节映射，详见 encoding.json。常量内联、重载选择和辅助类差异可能影响观察。
3. `fixture-comparison.json` 的 target_compile 记录候选与原版依赖能否直接编译测试及缺失符号。另用冻结的完整测试字节码，在原版、候选上分别运行两次。运行时不加载新版生产库。LINKAGE 表示运行时链接错误，NO_BASELINE 表示缺少可比基线。整条 DIAGNOSTIC_ONLY 路径不能替代任何原始测试，不能用于放行。


### 测试依赖的部分恢复与隔离复跑

`fixture-probe/report.json` 中的 `PARTIAL` 表示缺失测试类可独立编译，已核对类名冲突和源码摘要，仅对指定套件提供。未消除的编译错误仍会阻断验收。

若旧版的 control 与 focus 和候选的 focus 都无法编译，旧版 legacy 可执行，且目标已冻结，历史审计可另做生产依赖诊断。用 javac 从上游修改前的 control 调用定位两个旧版套件共同缺失的方法，只允许上游补丁未改动的静态声明与有限的传递依赖。两侧必须能加入同一组成员，保留所有原测试。分别构建，在相同测试字节码下复跑 legacy、control、focus，撤销候选后再核对 focus。结果见 `test-dependencies/report.json`。此处改变了生产环境，结果只用于诊断，不能替代原始基线或放行候选。

## 测试辅助方法迁移

启用历史审计和本地 Git 历史后，完整测试预检会识别 javac 报告的缺失方法或参数不匹配。适用范围是旧版已有测试类中的静态辅助方法。保持目标测试和断言不变，不要求模型或网络。

1. 在固定的上游变更前提交中查测试源码。通过 JDK 编译器 API 取得调用点、方法引用及字段引用所绑定的声明，再按调用关系选择重载、跨类静态方法和简单的 static final 常量。单套上限 32 个成员。缺少的新测试辅助类沿用已有的测试依赖恢复流程。
2. 用 Tree-sitter Java 将需要的声明和显式导入加到旧版测试类的副本，核对原有成员及迁入成员的原文。旧版同签名方法体不同、需要实例状态、出现测试或生命周期注解、同名类型冲突时停止自动接入。不能解析的通配导入、动态调用、反射及未建模的依赖仍需人工判断。
3. 在原版生产类路径上重新编译，检查测试类没有覆盖依赖库中的类。比较原有成员前后的调用绑定，并复核测试和迁入声明的绑定。通过后只为对应的完整套件增加编译输入，保持 JUnit 选择列表不变。测试源副本和编译结果纳入原有冻结与重复执行检查。

查阅 `fixture-probe/report.json` 和各套件的 `plan.json`。NATIVE 表示可进入常规验证。若预检需要新版 API，可在 `fixture-replay/<套件>/plan.json` 查看通过上游编译环境解析的候选方法。此时 `fixture-comparison.json` 中的 target_compile 记录原始候选编译，projection 记录叠加测试辅助方法后的编译。resolved、introduced、missing 对应消失、新暴露和仍报告的符号名。新暴露的符号可能来自传递依赖，不能据此直接改动生产代码。诊断分支始终保留原生基线失败。

## 跨版本生产 API 迁移

在有固定 Git 历史的 classpath 项目中开启 `--historical-audit --target-coverage tools/evidence.json`。沿用 `--verify`、`--trust-tests`，以及已有 JaCoCo Maven 锁中的 ASM 和 asm-tree。工具仅处理已知补丁的完整测试在原生编译或辅助方法投影后仍报告的缺失符号。需要可重建的历史模块和已冻结的完整测试字节码。缺少前提或 ASM 不可用时不产生可交付结论。

- 先用 javac 的缺失符号缩小范围，再由 ASM 读取测试中实际调用的类、方法和 JVM 描述符。比对上游编译结果、历史 JAR、源码重建版及原候选。这里不根据方法名或注释推断等价。
- SAME_READ 表示同一类中有唯一方法直接读取同一 private final 字段，描述符和符号化指令一致。新增 API 保留上游原方法体，避免转调可覆盖的方法。
- EXTRACTED_READ 表示上游调用方只在原有直线代码中提取了一段字段取值逻辑。把该调用展开后，须与旧方法逐条一致。仅支持无参取值及必要的类型转换。保留旧调用方，不能假设取值没有副作用。
- 缺少状态、字段声明不一致、匹配多义、涉及分支或缺乏对应表达式等情况均停止自动迁移该项。此轮仅支持顶层类型中的无参实例方法。表达式一致的结论以相同输入状态和外部调用语义为前提，无法证明不同版本的构造过程、时序、线程安全或行为整体等价。

每份触发的候选下查看 `api-migration/report.json`。变更在独立目录编译。用 javac 核对重载选择和描述符，ASM 比对迁入方法指令，japicmp 复查兼容性。重新编译完整测试，使用冻结字节码两次运行并比较 JUnit 实例、原有回归和可用的专项测试。运行时仅在原候选和旧库之前叠加本次重编的类。

`production.patch` 叠加在原候选上，`combined.patch` 直接对应目标旧版，两者选一。只有 REPLAYED_FOR_REVIEW 表示完成了此项对照。先查看剩余缺失项（suites 下 target_compile 的 missing，存在 projection 时看 projection.missing），以及每套测试的 before、after、changes。新 API 扩大了原变更范围，这份独立补丁始终需要复核，不能覆盖原候选、冻结的契约或最终 accepted 判定。ASM 具备的匹配能力不等于对所有输入的正确性证明。

## 历史构建平台诊断

在历史审计命令上增加 `--historical-platform`。当原模块重建失败时，查看 `platform-replay/report.json`。此诊断针对 Java 6 或 7 字节码，要求参考 JAR 的主清单能唯一识别更高的构建 JDK，且构建版本不高于 8。生产编译器应支持目标版本并提供已锁定的 ct.sym。构建 JDK 只能作为平台 API 的线索，无法从中确定历史 bootclasspath。

工具沿用完整的历史源码和原生产编译器，从 ct.sym 取对应平台的签名，只在独立目录中用 javac 的 -bootclasspath、-source 和 -target 重建。可选 `--build-deps <Maven锁文件>`，只在 javac 缺包、模块内嵌 POM 直接声明、受信任锁文件摘要有效且包来源唯一时补充编译路径。未解析到原始依赖版本时，锁定制品只用于诊断。测试运行路径不增加这些依赖。保留原始失败记录，不改变原始 release 或生产候选。

检查所有普通类及内部类的名称和字节码版本、japicmp 的 API 结果，再以原测试字节码逐项复跑两次，核对旧版的测试身份及结果。REPLAYED 表示三个套件的观察结果可重现，其中可能包含原本就存在的失败。PARTIAL 表示部分套件缺少基线。BLOCKED 表示条件不足或证据不匹配。上述结果均不构成交付许可，也不证明可在原始 Java 6 运行环境中执行。

## 正式组合候选与停止条件

开发版将 `--offline-lifecycle <ASM锁文件>` 与 `--repair` 组合使用时，在原生候选未通过且已获得可复核的本地状态方案后，进入一次 `COMPOSE`。仍需固定 Git 历史、可信测试与覆盖率工具。单独运行状态诊断时不生成该修复轮次。没有状态方案时，普通修复流程保持原状。

1. 只接收本次运行的内存源码。验证源码摘要、历史目标及原生产文件范围。已有回调冲突时，只有经复验的修订源码才参与组合。空委托契约冲突即使进入正式复验，也保留否决权。
2. 将历史依赖、上游访问器、状态写入、子类委托及读取保护汇成 `composed/candidate.patch`。另将冻结的辅助方法和缺失的测试类输出到 `composed/test-support.patch`。核对旧版测试源码与 Git 版本，辅助代码只加入对应套件的编译输入。测试选择器、断言、测试用例和冻结的基线均保留。
3. 重新独立编译生产依赖，逐文件撤销。仅在全部依赖具有原验证规则要求的必要性证据时，才可标记 FILE_MINIMAL。仅为测试所需的生产访问器不能据此认定为生产编译依赖。
4. 将新源码交给与初始候选相同的验收入口，重新运行编译、japicmp、调用绑定、旧版回归、前置依赖回归、历史验收、审计与兼容性条件检查。完整 control 与 focus 再从源码构建并复跑，核对测试身份、跳过状态、辅助方法绑定与字节码。启用 restore_fixtures 的配置可以解析 JUnit Jupiter 的显式外部 MethodSource 字符串，来源须在可信历史测试目录中唯一可定位。
5. 原门禁、旧版兼容性、前置依赖回归、状态范围、完整测试中任一项有阻断时，保留初始候选。无法比较的旧版测试不会被候选侧新执行的结果代替。组合流程最多尝试一次，跳过原来的重复改写路线。需要人裁决行为契约时标记 REVIEW_CONTRACT，缺少验证证据时标记 REVIEW_EVIDENCE。

首先看 `repair.json` 的 selected 和 stop，再看 `composed/composition.json`、`composed/report.json` 和 `composed/independent/report.json`。只有正式通过并选中时才将两份补丁一起导出到本次任务顶层。子目录存在补丁不代表已经接受。每次任务使用新的输出目录。

## 状态与生命周期迁移

离线路径在历史审计命令上增加 `--offline-lifecycle <ASM锁文件>`，保留固定 Git 历史、覆盖率工具和受信任的测试配置。与模型选项互斥。此路径复用下述 ASM 分析、编辑、javac、japicmp 和独立回放。状态所属类不在补丁内时，仅在历史 Git 源码与重建模块吻合时纳入。状态写入必须可唯一定位，仅处理正常返回时的单向布尔变更。

本地规划器先保留已有委托，按上游事实迁移状态和读保护。对于可观测的单一旧构造入口，工具用回调客户端核对异常身份、回调次数、重试和最终状态。只有观测到冲突并能拆分新旧入口时才尝试修订。若非空输入恢复但引入空引用回归，还要用三份实现的重复观测验证第二次修订。原有空输入异常与上游要求不一致时保留 HISTORICAL_NULL_CONFLICT。没有观察到冲突也不能推断所有子类兼容。

查看 `lifecycle/report.json` 和 `lifecycle/feedback/report.json`。这个选项会执行额外的本地客户端与测试。Mockito 自附加失败时可用原 classpath 中唯一匹配的 Byte Buddy agent 做独立运行对照。所有变体只供复核，主补丁、冻结条件和交付判定均不变。

在上节的 classpath 命令上增加 `--deepseek-lifecycle /absolute/path/to/classpath.lock.json`，需要 Git 历史、可信验证配置及覆盖率工具。用现有 `backportx resolve` 解析 `org.ow2.asm:asm-analysis:9.8`，保留其传递依赖 asm-tree 和 asm。锁只放分析器路径，运行时仍用原项目的库。普通命令默认不开启此功能。

启用后，仅在生产 API 分析发现缺失的布尔状态并满足约束时调用模型。需要本地设置 DEEPSEEK_API_KEY。请求包含相关新旧生产方法体、字段与读取方法、类型和方法名、调用目标及控制流摘要。只在允许外发这些片段时开启。一次任务内复用相同请求，调用计数和回执见各次候选的 lifecycle/report.json，独立于原修复规划器。

支持的首个模式是私有布尔字段从默认 false 单向变为 true。ASM Analyzer 与 SourceInterpreter 检查写入者、值来源和正常返回点。只允许上游在旧操作后追加一次常量写入，无参写方法中存在分支、异常处理或多个写点时停止。对本次涉及的子类，可保留完全相同的父类委托，或按上游将直接调用换成父类调用，保留其余操作。读取方法可在旧方法体之前添加来自上游的保护条件与常量返回。多状态、并发与跨对象协调仍需人工分析。

DeepSeek 返回结构化决策。工具不执行模型代码，也不接受模型提供的测试或验收结论。查看每份候选下的 lifecycle 目录。

- task.json 和 plan.json 保存生产证据与通过结构检查的方案。before.json 和 after.json 记录 ASM 分析。已存在的父类委托列在 already_delegating，未覆盖的覆写和读取点列在 scope。
- candidate.patch 从目标旧版应用。increment.patch 从原候选叠加生产 API 迁移后的源码应用，两者选一。
- verification.json 和 acceptance/decision.json 保存编译、重载、API、原生测试及原契约判定。replay 使用冻结测试字节码，fresh 使用本次编译的测试字节码。测试辅助方法投影、补充环境或外部探针只提供诊断信息。
- REPLAYED_FOR_REVIEW 表示完成独立回放。扩大生产范围的方案保持 accepted=false，不能覆盖主结果。正常返回仍可能包含内部处理过的异常，尤其需要检查外部子类的回调与重试行为。

## 历史行为契约与冲突反馈

使用上一节命令时，附加 `--deepseek-conflicts` 可开启冲突反馈。需要 `--deepseek-lifecycle ASM_LOCK`、允许执行受信测试与项目代码、已配置的模型和历史 classpath 中的 Byte Buddy。默认关闭。模型收到相关生产方法、构造入口的签名和方法体、旧版入口标记和差异数值。不发送测试代码、测试名称、路径、原始日志或凭据。首次生命周期决策和反馈决策单独计费。每个不同任务最多一次路由修订，且仅在可复现的空对象回归时允许一次补充决策。相同输入在同一次运行内复用。

反馈请求限定 90 秒、1,024 个输出 token。总时限通过 POSIX 主线程实时时钟实现，若平台不支持、当前非主线程或已有定时器，反馈会停止并保留复核状态，不替换宿主计时器。这个限制只影响新增的反馈请求。首次生命周期提案沿用原客户端设置。失败结果在本次任务中不会自动重试。

### 如何识别冲突

1. 在原本支持的单向布尔状态迁移基础上，从父类写方法中提取唯一的 this 方法引用，查找一个具体覆写。使用 Byte Buddy 构造测试替身和外部子类，要求存在可唯一确定的单参数公开构造方法、能抛出相应异常的委托对象，以及可覆写的单异常参数回调。
2. 在原库和迁移状态之前的候选上分别运行两遍，要求结果一致。对默认、吞掉异常、原样重抛三种策略分别执行成功和失败，再调用一次。记录是否收到同一异常、回调次数、底层调用次数、后续重试和状态。缺少观测、歧义或不稳定都保留复核结论。
3. 与首次状态迁移结果逐项比较。没有差异时不再调用模型。若存在差异，只支持新旧构造路径能区分、显式委托给父类、旧实现直接操作委托对象且其余语句一致的一类修复。模型为每一个构造入口选择直调或父类委托，也可以停止。工具只按受限结构生成代码，不允许删除测试、修改验证范围或按类名和输入值分支。
4. 候选中增加私有只读路由标记，并把状态变更集中到同包可见的 final 方法。原有与新增路径均只在对应操作正常结束后写入一次。不能证明其他子类和外部调用者不受影响时仍需人工复核。未覆盖多层构造链、并发状态机及任意回调协议。

5. 如果非空委托的冲突已解决，但完整套件原本通过的用例出现空指针异常，工具会用同一个已确认的构造方法传入空委托，在历史库、首次方案、修订方案上各重放两遍。仅在首次方案正常更新状态而直调出现空指针异常时，允许模型补充选择空对象的处理路径。非空路径保持冻结。若历史库抛异常而上游测试要求正常返回，必须保留历史冲突并交由维护者决定。

### 环境与验收

出现 Mockito MockMaker 初始化和 JVM 自附加失败时，仅在受信 classpath 中能唯一识别已有 Byte Buddy Agent 且其清单入口匹配的情况下，额外执行预加载对照。工具不下载新依赖，不替换原配置。启用此选项意味着允许运行该测试代理，应确认 classpath 可信。原生编译、原环境测试、带辅助方法的编译和补充环境分开记录。

在各次候选的 lifecycle 目录下查看 old.json、prior.json 和 feedback/first.json。feedback/report.json 记录差异与模型调用情况，runtime 和 paired 为环境对照。修订成功生成时，feedback/下的 candidate.patch 供旧版直接应用，increment.patch 只供首次生命周期方案应用。updated.json 和 acceptance/decision.json 分别记录复测轨迹与历史验收结论。若存在 feedback/refinement/，上一级的补丁是被拒绝的中间结果，详见 rejected.json。补充方案位于 refinement/ 下，其中 candidate.patch 依然从目标旧版应用，increment.patch 从首次生命周期方案应用。不要叠加两个增量。

- HISTORICAL_NULL_CONFLICT 表示非空路径已恢复且补充对照通过，空委托处理仍有新旧差异，禁止直接交付。
- NO_OBSERVED_CONFLICT 仅代表已观测的行为一致。
- CONFLICT_RESOLVED_FOR_REVIEW 表示此次差异在已检查路径上消失，仍须查阅严格验收结论和未覆盖项。
- REVIEW 或 UNAVAILABLE 说明需要进一步复核或缺乏证据。补充实验一律保持 accepted=false 和原主结果，不能用模型结论或补充环境替代原门槛。


## 联合语义修复

使用 JDK、japicmp、可信 JUnit 配置和已固定的覆盖工具清单。在隔离环境中设置 DEEPSEEK_API_KEY，仅使用获准发送的生产源码。模型功能默认关闭。

~~~sh
backportx port --before before --after after --target old \
  --verify environment.json --trust-tests --target-coverage tools/evidence.json \
  --deepseek-agent --repair --out result
~~~

1. 在生成候选前冻结测试身份、旧版结果、变更目标、条件及历史模块重建结果。历史审计的 `initial/feasibility.json` 记录已知障碍。NO_KNOWN_BLOCKER 仅表示尚未发现固定阻断项。若源文件无法对齐，命令可能在冻结前返回 BLOCKED，不会要求模型猜测所属文件。
2. 联合模式支持生成阶段的方法体冲突。能生成初稿时，先验证确定性初稿。已有可采纳结果、契约冲突、非纯修复、测试不稳定或没有可观察差异时不要求模型改代码。仅缺补证时保留本地诊断。若有可复现的行为失败，回滚缺口仍会阻止交付，但不再需要模型先选择下一步才能尝试修复。不可重建的审计环境仍只允许诊断，不能放行。
3. 模型可通过 read 只读查询三份生产快照。修订阶段还可用 dependency 和宿主给出的成员 ID 查询调用关系。结果区分 javac 绑定与源码推断，未命中快照不代表旧版本一定缺少此依赖。初始冲突必须一次解决宿主列出的全部冲突。行为修订可在上游修改且能对齐的已有方法中选取子集，跨类、跨文件一起提出完整方法体。宿主重新解析变更，核对成员、旧版效果和调用边界。已有方法修订沿用原有词法限制，依赖扩展由本机 javac 与可选的固定 Git 历史决定。未支持任意新增文件、变更签名或自行修改测试。带有已迁移前置提供者的行为修订会被范围检查拒绝。
4. 联合循环的上限为 4 次请求，含只读查询，至多 2 份提案。上下文包含相关生产代码、先前提案、汇总结果和阻断类别。结合另行启用的反馈、策略或生命周期选项时，各自的请求预算另计。单独使用 `--deepseek-agent` 而不带修复选项时沿用原探索模式。 在默认联合模式下，EXPAND_CHECKS 直接交给语义修订，访问范围处理仍由本机执行。显式指定旧反馈分支时保留其独立行为。
5. 在 `semantic-N/` 下逐份复核，继续使用同一验收摘要与条件。查看 `semantic.json` 了解请求次数、拒绝原因与验证结果。失败修订不会替换已有初稿。初始方法冲突没有现成候选时，可能保留未通过的诊断稿。必须核对最终退出码、`report.json` 的 accepted 及历史审计结果，不能按补丁文件是否存在判断通过。

## 使用 GPT 提案

另一路模型入口使用已安装且已登录的 Codex CLI。使用前在同一终端核对 `codex --version` 和 `codex login status`。在该 CLI 支持的 GPT 型号中选择。连接所需的代理参数可由宿主环境传入，项目不固定端口、密钥或账户。示例需要可信 JDK、japicmp、历史版本环境及覆盖工具清单。

~~~sh
backportx port --before before --after after --target old \
  --verify environment.json --trust-tests --target-coverage tools/evidence.json \
  --gpt-agent --model gpt-6.3-astra --out result
~~~

选择此入口会启用联合修复及历史审计，不能同时使用 DeepSeek 专用选项。仅使用经过批准的生产源码。每次请求独立执行，使用临时只读工作区，禁用搜索、子代理、应用、Shell 和钩子。不接受 CLI 返回的外部工具动作。模型若提出符号查询，宿主只从三份生产快照中读取声明和调用方。CLI 仍有自己的系统指令和用量，使用该适配器无法严格等同于裸 API 对照。实验使用的 Codex CLI 版本为 0.180.0-alpha.5.1。

默认 medium，`--thinking` 改用 high。最多 4 次调用、2 份提案，单次 240 秒。默认单次输出接收上限 6,500 token，可用 `--agent-max-tokens` 调整。宿主按 CLI 用量回执在生成后检查上限，无法用它限制实际消耗。检查 semantic.json 中的 events、receipts 和 reason。请求返回不等于有效提案。无效查询会终止本轮，验收要求保持不变。

联合 DeepSeek 默认使用结构化反馈。GPT 路径可加 `--structured-feedback` 启用。宿主在本地比较旧版与候选的同名测试项，只额外发送分组计数、变化方向、有限异常分类及拒绝原因解释，不发送测试名、断言文本、具体预期数值或日志。相反结果是需要检查的信号，单凭测试标识不能证明输入完全相同。对没有初稿的冲突，第一次请求尚无候选反馈可追加。

Java 运行仍需本机隔离。正式使用时应隔离模型凭据与测试环境，审核报告及未采纳的诊断稿。工具不会自动部署候选。

## 补丁适用性与继承测试

在受信任的 classpath 测试环境中，使用准备好 legacy、control 和 focus 的配置，对未改动的目标版本单独做预检。

```sh
backportx port --before before --after after --target old \
  --verify env.json --trust-tests --assess-only --out assessment
```

此模式不调用模型、不生成候选，返回 3 表示没有已验收补丁。检查 assessment/applicability.json 和 report.json。历史验收和修复模式也会在候选生成前记录适用性，修复模式的证据位于 initial/ 下。纯差异生成不启动测试。

| 状态 | 证据与动作 |
|---|---|
| ALREADY_APPLIED | 涉及的生产文件逐字节与修复后源码一致，测试及身份校验满足要求。无需重复应用该源码补丁，不能推论部署包状态。 |
| TARGETS_ALREADY_PASS | 稳定的目标测试已经通过，其他检查未给出阻断，但无完整源码一致证明。修复模式在生成候选前暂停，需补充能区分新旧行为的用例。 |
| REPRODUCED | 两次基线运行都在目标声明中发生断言失败，控制组与历史套件通过。不能仅据此归因于特定代码。 |
| REVIEW | 测试身份、环境、范围、异常或断言证据不充分。单独预检止于此，原有修复流程仍可继续诊断。 |

仅支持已对齐的已有功能修复判定。新增 API 和混合改动走原流程。预检不授予验收通过，baseline_gate_blockers 保存原判定。继承测试要求可验证的 JUnit Jupiter 或 Vintage 简单无参方法身份。通过 JDK 解析测试类继承链，保持每个子类的执行 ID。子类自有的辅助测试须在两套基线中具有相同身份和相同类文件，且不与已知方法同名。无法确定时保留原阻断。动态测试、继承的参数化方法和接口默认方法暂不扩展。

## 三版本语义预检

选择性开启 `--semantic-assessment`。该选项需要受信任的 classpath 配置、上游变更前后和旧版的生产源码、JUnit Platform Console 和已有 JaCoCo 清单。下面的命令只做诊断，不创建候选或调用模型。它会编译和执行三份代码，仅用于可信来源。

```sh
backportx port --before before --after after --target old \
  --verify env.json --trust-tests --assess-only --semantic-assessment \
  --target-coverage tools/evidence.json --out inspection
```

如需从本地 Git 恢复缺失的上游类型，可同时提供已固定的 `--history`、`--upstream-base` 和 `--target-rev`。上游前后依赖的补充源码摘要必须一致。保持旧版依赖不变。修复时可同时启用 `--repair --semantic-assessment`，具体用法见下文。

查看 `applicability.json` 的 `semantics` 以及 `semantics/observations.json` 的逐用例证据。修复模式下在 initial/ 中查看。语义状态与原预检、交付状态分开记录。纯预检按原协议返回 3，accepted 和 release 均为 false。

| 观察 | 含义 |
|---|---|
| LOCAL_GUARD_ABSENT | 上游修改的是条件返回值，旧版同一方法是无分支的直接返回，目标测试表现与修复后相符。仍应检查间接路径。 |
| POST_BEHAVIOR_OBSERVED | 不同实现满足能区分上游前后的已测断言。范围仅限已覆盖的输入。 |
| SAME_FAILURE_OBSERVED | 上游修复前和旧版在同一测试上出现一致失败，修复后通过。 |
| BLOCKED_SUITE_REPRODUCED | 整套测试编译失败，隔离原目标方法后复现相同失败。原验收阻断保留。 |
| SUITE_BLOCKED_UNCONFIRMED | 整套测试受阻，尚无法建立三版本行为证据。隔离测试可能已有局部观察。 |
| INCONCLUSIVE | 证据缺失、冲突、执行不稳定或测试无法区分上游变更。 |

首版限于可对齐的已有方法修复，最多 8 个修改方法及 8 个能单独寻址的简单 JUnit 执行。只对原套件编译失败尝试隔离。方法覆盖和修改行命中不能代替独立验收。未覆盖的间接路径、参数化或动态测试、无法编译的上游文件均不作等价推断。

### 受阻测试迁移与修复反馈

在前述命令中将 `--assess-only` 换为 `--repair --historical-audit`，保留 `--semantic-assessment`、覆盖工具清单和受信任的测试配置。默认离线，项目源码与验收输入保持原样。

1. 仅在目标套件编译失败时尝试迁移。先隔离原目标，按 javac 指出的文件和行号检查显式导入。Java 语法树中仍有引用的符号、通配导入均保留。配置了固定的 Git 历史时可补齐测试辅助类。目标方法逐个核对摘要。
2. 原测试确实依赖新 API 时，允许仅在编译隔离测试时提供上游修复后生成的类。运行时移除该层，在旧版上重放两次。编译期常量可能内联，`COMPILE_ONLY_API` 不能证明旧版本已具备新行为。上游移除了旧方法也保留原阻断。
3. 对每个有构建产物的候选，使用同一组测试字节码重放两次，核对 JUnit 身份、候选摘要和原始输入。在各候选目录查看 `semantic-replay.json`。迁移过程见 `initial/semantics/migration.json`。缺失、跳过、身份变化或不稳定都不能放行。原有一票否决继续生效。
4. `repair.json` 保留语义预检摘要，`report.json` 的 `next_step` 区分同一测试身份下的新旧预期差异与已被上游删除的旧测试。启用已有模型修复选项时，仅给模型追加分类、计数和可对齐的任务编号。三版本明确复现且候选仍失败时可触发行为修订。原测试环境受阻仍须先恢复，局部通过不触发自动放行。

### 跨版本行为契约决策

沿用受阻测试迁移的命令。离线比较旧版、上游补丁前和上游补丁后的断言。在允许外发生产片段时加 --deepseek-agent 进行语义修复。模型收到获准的方法上下文及分类反馈，原始测试、堆栈和日志留在本地。

~~~sh
backportx port --before before.json --after after.json --target target.json \
  --verify env.json --trust-tests --repair --historical-audit \
  --semantic-assessment --target-coverage tools/evidence.json \
  --deepseek-agent --out result
~~~

受支持的案例需要可定位的旧版 JUnit 失败帧和可重复的候选重放。引擎读取 Java 语法树，对齐直接调用和字面量参数。对于返回值变化，还要求旧版与上游补丁前的预期相同，并用 JDK javap 核对旧测试和新测试中的静态方法引用。对于异常路径，要求调用前的同层语句一致，旧测试直接调用，且上游补丁前后均有匹配的 assertThrows。方法改名、测试删除、异常类型短名称或相同的测试标识均不足以单独证明冲突。

| 本地建议 | 后续动作 |
|---|---|
| REVIEW_CONTRACT | 对照本次改动的预期或追查更早的行为差异，保留旧版失败，等待兼容性决策。 |
| RESTORE_TESTS | 恢复完整套件。诊断重放无法补齐正式基线。 |
| VERIFY_EVIDENCE | 对照覆盖缺口、回滚结果和审计要求。目标通过仍可能需要补验证。 |
| RETRY_REPAIR | 交给既有修复路由，继续检查环境稳定性、可编辑范围和真实的行为差异。 |
| KEEP_VERDICT | 保留已通过的独立验收结果，无需调用顾问。 |

各候选目录中的 contract-decision.json 记录触发位置和产物摘要。lines 依次是旧版、上游补丁前和上游补丁后的测试源码行号。semantic.json 保存本地分流 route、预检 preflight、模型动作 events、调用回执 receipts 和停止原因 stop。模型可读取、提出完整方法体或主动停止，不能扩大可编辑范围、批准自己的提案或改变验收条件。旧版单独的云端契约选择步骤已移除。

判断反映有限的源码及运行证据。相同字面量不保证外部环境、全局状态或对象状态相同，断言期望的变化也无法单独证明维护者意图。重载不明确、参数化和动态生成等不支持的场景保留未决状态。

### 前置行为追溯与补充验证

在已启用修复、历史审计和语义预检的命令中加入 --complete-evidence。只对有冻结证据、构建成功且原验收未通过的候选尝试。新增运行会执行历史测试目录中的代码，限于可信工作区。默认不联网。若已有 --history 及对应版本参数，引擎沿用固定区间。单独指定 --behavior-history 可隔离诊断与原有编译依赖解析，两者互斥。

~~~sh
backportx port --before before.json --after after.json --target target.json \
  --verify env.json --trust-tests --repair --historical-audit \
  --semantic-assessment --target-coverage tools/evidence.json \
  --complete-evidence --behavior-history /path/to/local.git "$UPSTREAM_PARENT" "$OLD_REV" \
  --out result
~~~

两个版本参数均为完整 Git 提交 ID。第一个指向主补丁的上游父版本，第二个指向要维护的旧版本。必须与传入的生产源码逐文件一致，并能验证祖先关系。该选项不会下载仓库。没有历史库时，覆盖和还原验证仍可执行。显式加上 --deepseek-agent 才会使用既有云端语义 Agent。补充试验只提供诊断信息，不改变验收结果。

- **前置行为**。当原测试期望正常调用，而补丁前后测试均要求抛异常时，从运行失败帧定位方法。对上游父版本中已被主补丁替换、旧版又缺失的单个条件检查进行 Git blame。要求单一来源提交和父提交、方法签名稳定、删除新增检查后其余语句一致。Git 三方合并只作用于目标方法，合并后再次核对变更范围。分别试验仅迁入前置行为、再叠加主补丁两种构建，保留旧套件全部失败。多来源、混合编辑、方法重载有歧义或历史缺失均可能需要复核。这里只保证单个条件检查的迁移范围，未搜索全局最小补丁。
- **覆盖缺口**。优先寻找直接相关的测试，找不到时再检查冻结目录下同包的历史测试，合计最多 8 个文件。超过上限记录未完成。使用旧环境编译，在历史版本、重建版本和候选上核对 JUnit 身份与结果，用 JaCoCo 映射 JVM 方法描述符。每个新覆盖的方法单独还原并重复执行。还原后仍全绿，只记录执行覆盖。
- **回滚缺口**。仅限可对齐的已有方法和完整冻结套件，最多 8 个修改方法。恢复全部修改的方法体并核对旧源码摘要，重新编译和重放，再切回候选。要求两轮结果、测试身份和原失败指纹一致。运行时错误重现与断言失败重现分别记录。

查看各次尝试目录下的 completion/result.json、contract-decision.json 和根目录 semantic.json。前置试验还会生成 provenance.json、prerequisite.patch 和可组合时的 composed.patch，均留在 completion/ 内。补充结果只能细化下一步建议，不能提升候选等级、移除已有阻断或替代独立验收。

## 离线行为修订（开发版，可选）

在原有可信验证参数上加 `--repair --offline-feedback`。自动启用历史审计，与模型模式互斥。仅在本地执行已授权的测试。原有 `--repair` 的默认预算不变。

- 如果目标方法与上游一致、重复运行仍有目标失败，限定在两边 javac 都能解析的相同调用路径内，检查至多四条边。只允许一个被多处使用的局部变量在初始化时补上游调用链。其余方法内容必须保持一致，重编译后按顺序核对调用签名。找不到唯一位置就停止。具体路径见 `revision/producer.json`。
- 如果常规修订引入了可撤销、可复现的共享校验回归，复用原有反馈流程，按调用方顺序取可投影的最长连续抛异常检查前缀。符合条件则执行新检查，其他输入保留旧检查。最多追加一次候选，并保留独立的范围核对、编译、撤销和历史验收。前缀只反映部分输入约束，不能证明所有调用等价。
- `repair.json` 保留尝试记录。以顶层 `report.json` 的 accepted、historical_acceptance 和 repair.selected 判断是否采纳。拒绝后保留原选择，子目录里的补丁仅供复核。
