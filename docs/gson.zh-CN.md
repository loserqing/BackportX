# 给 Gson 2.10.1 回移一处时区修复

[English](gson.md) · [安装说明](../README.zh-CN.md#安装与试用)

服务器采用 UTC 时区。Gson 读取一条带 PST 时区的日期后，再写出日期时仍应使用 UTC。老版本会沿用上一次读到的 PST，实际输出为 00:00 PST，业务期望是 08:00 UTC。

[上游提交](https://github.com/google/gson/commit/58d1a9f0eb396ff64a622532e2ba5c5c726165e6)修改了三个方法，新增了一条断言用例。本例把这次变更回移到 [Gson 2.10.1](https://github.com/google/gson/tree/2ce6a6106c22bf0cce2e39f68b0da2f117d6e66b)，最后保留人工复核。全过程无需模型。

## 1. 从公开源码准备环境

在已激活虚拟环境的仓库根目录运行。先查看[下载脚本](../examples/gson.py)。它从 GitHub 取出提交前、提交后和旧版各三份生产文件、一份测试文件，从 Maven Central 下载旧版二进制及测试依赖，校验摘要后写到新目录。此时还没有执行 Java 测试。

```sh
backportx setup --download --coverage
python examples/gson.py --download
cd out/gson
backportx init --before before --after after --target old \
  --classes lib/gson-2.10.1.jar \
  --dependency lib/truth-1.4.2.jar \
  --dependency lib/guava-32.1.3-jre.jar \
  --dependency lib/failureaccess-1.0.2.jar \
  --historical-acceptance
cat environment.json
backportx doctor --verify environment.json --target-coverage "$VIRTUAL_ENV/share/backportx/coverage.json"
```

检查配置。三个版本的测试类同名，所处目录不同。`focus` 来自修改后的上游，`control` 来自修改前的上游，`legacy` 来自维护分支。旧版字节码目标为 Java 7，本次用 JDK 17 执行验证。预检只确认工具、路径等前提，测试能否编译还要看实际运行。

## 2. 审阅测试并运行

确认源码、依赖和测试可信后，在隔离环境中运行。测试拥有当前用户权限，BackportX 没有内置操作系统沙箱。运行 init 末尾打印的命令或下面的等价命令，二选一。

```sh
backportx port --before before/src/main/java --after after/src/main/java \
  --target old/src/main/java --out out/verified \
  --verify environment.json --trust-tests --summary \
  --historical-acceptance --target-coverage "$VIRTUAL_ENV/share/backportx/coverage.json"
```

**预期退出码为 3，结论为 HISTORICAL_REVIEW。** 新增断言恢复通过，上游测试从 11/12 变为 12/12。旧版和对照组各自保持 11/11。撤回补丁后，原来的失败再次出现。

严格验收还检查每个改动方法。普通日期方法有直接证据，两个 SQL 方法 `SqlDateTypeAdapter.read` 和 `SqlTimeTypeAdapter.read` 标为 `NOT_EXERCISED`。合并前仍需补充覆盖这两个方法的测试，并运行完整项目构建。当前示例只验证选取的源码和测试。

## 3. 查看结果

```sh
backportx show out/verified
cat out/verified/acceptance/decision.json
```

重点看 `unsupported` 中列出的方法和 `body_replay` 中已确认的断言。候选补丁为 `out/verified/candidate.patch`，路径相对生产源码根目录。工具不会自动应用或提交修改。

缺少 Truth 等依赖时，摘要会显示首条编译错误和日志位置。修正配置后换一个新的 `--out` 目录再执行，保留原始结果。不要通过关闭严格检查来消除复核提示。
