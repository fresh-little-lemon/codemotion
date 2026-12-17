# Claude Code 的 Ultracode 与目标检查

在 H4 用同一对原片和白模、同一段审阅要求、同一套媒体工具和同一台 DeepSeek-V4.1-Flash-1214 服务，分别运行两版 Claude Code。两版的普通入口都发出了动态工作流指令并派生助手。带 `/goal` 的入口保留了 `xhigh` 和工具列表，但没有在初始消息中附加那段指令。两个现象都可以从真实请求复核。

## 镜像与执行范围

| 镜像标签 | ID 前缀 | Claude Code |
| --- | --- | --- |
| `codemotion-base:4980b80908d8` | `4980b80908d8` | 2.1.310 |
| `codemotion-claude:v8b-2.1.351` | `ebfe89f26260` | 2.1.351 |

新镜像从固定的 v8b 层派生，仅替换官方 Linux x64 可执行文件和对应授权说明。构建时查询 [npm 的官方包](https://registry.npmjs.org/@anthropic-ai/claude-code/latest)，校验平台包的完整性，运行新旧两个 `claude --version`，把实际 ID 写入 `env/claude-code/<版本>/image.json`。版本号固定后用镜像 ID 启动。线上 v8f 继续使用原有 `codemotion:v8c-fps`，没有改标签或覆盖历史任务。

输入是 v8b 的 `v8b_b7e1329886c0cabd4477`。模型直接查看原片和白模，要求对照构图、物体、动作和时间，给出带时间点的结论。每组使用新会话、独立 HOME 和项目目录，输入只读挂载。都启用 `--effort ultracode`，模型上下文 262,144，输出上限 32,000，压缩窗口 230,144。正式对照使用 `auto`，不在用户任务里指定委派。

## 现场结果

每行是一对素材上的一次真实会话。这里计数的主请求通过主 transcript 的 requestId 与抓包对应。子任务、目标判断和其他辅助请求单列。耗时包含 H4 同机白模负载下的排队和媒体工具运行。

| 版本 | 入口 | 带 Ultracode 指令的主请求 | Workflow 启动 | 子会话数 | 完整子结果 | 会话时长 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 2.1.310 | 普通 `-p` | 94 / 94 | 1 | 5 | 0 | 61 分 55 秒 |
| 2.1.310 | `-p "/goal …"` | 0 / 49 | 0 | 0 | 0 | 28 分 24 秒 |
| 2.1.351 | 普通 `-p` | 85 / 112 | 1 | 3 | 0 | 80 分 39 秒 |
| 2.1.351 | `-p "/goal …"` | 0 / 34 | 0 | 0 | 0 | 11 分 21 秒 |
| 2.1.351 | 普通 `-p` 加 Stop hook | 68 / 88 | 1 | 5 | 5 | 247 分 42 秒 |

一次工作流可以派出多名助手。两条普通会话的主智能体后来分别对自己的工作流调用 `TaskStop`，日志是 `stopped`，工作流日志只有启动事件。2.1.351 的普通会话中间发生一次自动压缩。2.1.351 的 `/goal` 最后一次目标判断约 33.2 秒时发生客户端断开，未收到完整的流结束标志，CLI 仍返回成功。记录退出码、完整目标判断和子任务结果时需要分别计数。

同版对照的首个请求，顶层 `system`、工具列表、模型、思考强度和预算一致。不同的是会话元数据和 `messages`。普通入口的 `messages` 中有客户端附加的工作流指南和 `role=system` 调度指令，目标入口则附加了命令处理和目标检查信息。[compare.py](compare.py) 能将首包交给当时的 `deepinfer-frontend:1.1.0-alpha.3` 离线重建最终文本，确认差异保留到模型输入。

## 为什么 v8b 没有子会话

2,953 个可用于训练和验证的会话都使用 `/goal`。按实际入口脚本和首个可用的完整 Messages 请求核对，2,441 个带 `--effort ultracode`，首包为 `xhigh`。另外 512 个没有指定 effort，首包为 `high`。全部会话的首包都没有 Ultracode 工作流指令。9,922 行包含 `Agent` 和 `Workflow` 工具定义，实际调用两者均为 0，主会话目录下也没有独立子会话。

在 8 个会话的较晚窗口能找到这段系统指令，出现在后台任务通知或继续执行消息附近。第一次处理斜杠命令时缺少指令，不代表整段会话永远收不到它。离线测试替换模型名、开启或关闭非必要网络开关、从设置文件启用 ultracode 都复现了入口差异。模型名替换用的是模拟服务，没有访问 Anthropic 模型。

### 附加诊断

- 保留 `/goal`，在用户任务里明确要求两路委派时启动了 2 个 Agent。主会话进入后台等待约 603 秒后，两个任务都被标记为已停止。单独提示允许委派时启动 1 个 Agent，主会话后来发出停止调用。两组只用于测试接口。
- 普通 `-p` 加原生 `Stop` prompt hook，可以让 Claude Code 自己附上 Ultracode 指令，保留单独的完成判断。两个版本的隔离测试都复现了第一次判断未达标、模型继续、第二次判断通过的过程。对照脚本只在 `--route stop` 下设置 900 秒判断超时和 `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`，避免后台等待到 10 分钟时被客户端截断。真实试验的工作流最终收到 5 个结果。总计 388 次请求，主会话 88 次，其他工作请求 297 次，完成判断 3 次。导出复核共 14 行，其中主会话 5 行、5 个子会话合计 9 行，382 个有效监督目标。该测试独立保存在实验目录。
- [Anthropic 的工作流说明](https://code.claude.com/docs/en/workflows#let-claude-decide-with-ultracode)区分思考强度和自主委派。[目标检查](https://code.claude.com/docs/en/goal)使用会话级 Stop hook。普通入口可以单独配置[完成判断](https://code.claude.com/docs/en/hooks#prompt-based-hooks)。[后台等待规则](https://code.claude.com/docs/en/headless#background-tasks-at-exit)说明何时会丢弃未完成的结果。

## 查看真实样例

实验根目录是 H4 和 H5 共用的 `/data/data1/lwm_workspace/gsy/codemotion/data/deepseek-v41-flash-1214/harnesses/delegation`。根目录中 `pair-310.json` 和 `pair-351.json` 是两版的对照摘要，`audit-v8b.log` 是旧批次统计。每个会话有独立的 `goal.txt`、`home/.claude/projects/`、`trace/` 和 `wire-store/`。

| 目录 | 入口 |
| --- | --- |
| `review-cabd4477-auto-plain-2`、`review-cabd4477-auto-goal-2` | 2.1.310 普通和目标 |
| `review-cabd4477-auto-plain-2.1.351-3`、`review-cabd4477-auto-goal-2.1.351-3` | 2.1.351 普通和目标 |
| `review-cabd4477-auto-stop-2.1.351-4` | 2.1.351 普通入口加 Stop hook |

直接看 `review-cabd4477-auto-plain-2.1.351-3/ms-swift-sft/raw/review-cabd4477-auto-plain-2.1.351-3-w000-0003.json`。这是构图助手，`…-0004.json` 也是它的轨迹。两份 JSON 都指向同一工作流调用。原生工作流日志在 `home/.claude/projects/<项目>/<session>/subagents/workflows/<run>/journal.jsonl`。本目录审阅件独立于 v8b 的正式训练数据。

## 复现

在 H4 的 CodeMotion 根目录运行。首次真实调用前确认测试入口 18105 指向同一代 1214 模型。普通入口和目标入口使用同一个版本、同一个编号但目录独立，重复运行需要换新编号。

```bash
cd exp/claude-delegation
python3 -B build.py --version 2.1.351
python3 -B audit.py
for image in codemotion-base:4980b80908d8 codemotion-claude:v8b-2.1.351; do
  docker run --rm --pull never --runtime runc --network none \
    -v "$PWD/stop_probe.py:/test.py:ro" --entrypoint python3 "$image" -Bu /test.py
done
ver=2.1.351
for route in plain goal; do
  python3 -Bu review.py auto --version "$ver" --route "$route" --run 7 &
done
wait
root=../../data/deepseek-v41-flash-1214/harnesses/delegation
python3 -B compare.py "$root/review-cabd4477-auto-plain-$ver-7" \
  "$root/review-cabd4477-auto-goal-$ver-7" --frontend deepinfer-frontend:1.1.0-alpha.3
```
