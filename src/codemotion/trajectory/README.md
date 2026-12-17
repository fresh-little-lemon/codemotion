# 从 Claude Code 会话导出多模态 SFT 轨迹

`codemotion.trajectory` 读取 CodeMotion 保存的 Claude Code 会话、HTTP 索引和压缩报文。一个监督目标对应一条可识别的客户端回复。主会话、子会话、压缩边界和模板长度共同决定样本边界。

## 查看一条训练数据

当前批次按[整条轨迹和自动压缩](WHOLE_WINDOWS.md)导出，包括真实压缩调用和普通动作。超过训练窗口的整条样本不进入本轮。

H4、H5 共用同一份数据。在 CodeMotion 项目根目录执行下列命令，按训练行号查看可读 JSON。将 `split` 改为 `held` 可以查看验证集。

```bash
d=$PWD/data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2
split=train
n=1
file=$(awk -F '\t' -v line="$n" '$1 == line { print $2; exit }' "$d/$split.tsv")
less "$d/$file"
```

| 路径 | 内容 |
| --- | --- |
| `training/{train,held}.jsonl` | 训练集和留出集，每行包含 `messages`、`tools` 和 `images` |
| `raw/<id>.json` | 同一行的缩进版本。工具定义从 JSON 字符串展开为数组，额外的 `provenance` 记录来源。消息、工具调用参数、监督开关、图片顺序与训练行一致 |
| `train.tsv`、`held.tsv` | 以 1 为起始的行号、相对路径、视频、来源组、智能体、压缩窗口、图片数、总 token、监督 token、静态包号和包内位置 |
| `training/{train,held}.index` | 供程序使用的逐行 JSON 索引 |
| `training/assets/image/xx/` | 按内容去重后的图片。训练容器按宿主机绝对路径只读挂载 |
| `.build/verified.json` | 发布后逐行核对、来源隔离、图片和监督标签统计 |

### 文件名和父子会话

以 `v8b_8550ed1c1ac29d3e2956-w001-0001-p01.json` 为例。文件名各段的编号从 0 开始，和 TSV 中从 1 开始的行号不同。

- `v8b_8550ed1c1ac29d3e2956` 是本次视频任务的 ID。
- `w001` 对应 `provenance.compact_index`。每个智能体独立计数。首次压缩前为 `w000`，遇到一次 `compact_boundary` 后变为 `w001`。
- `0001` 是这个任务导出的第 2 段轨迹。主会话和子会话共用递增序号。同一窗口内，若请求链断开或历史、工具集合变化，也可能产生多段。
- `p01` 仅出现在旧版数据中，是该段按 Qwen4 模板实测超长后切出的第 2 部分。未切分时省略。每次切分追加一个 `p` 后缀，`provenance.parent` 记录切分前的 ID。相邻部分可能保留相同的历史，每个动作只监督一次。

训练行在发布时打乱。旧版例子的 `p00` 和 `p01` 在 v1 训练集的第 8,323 行和第 2,654 行。若要按时间审阅同一智能体，先按任务 ID 和 `provenance.agent` 筛选，再按文件名排序。

子会话由 `provenance.agent` 标识，主会话为 `main`。客户端还可能在 `.meta.json` 中提供分工、层级和父调用，对应 `agent_type`、`spawn_depth` 和 `parent_tool_call_id`。例如 [v8f 的独立实验](../../../exp/v8f/REVIEW.md) 在 `data/deepseek-v41-flash-1214/v8f/review/live01/ms-swift-sft/raw/` 中保存了父子会话。

| 文件 | 如何对照 |
| --- | --- |
| `live01-w000-0000.json` | 主会话第 37 行是第 3 个 Agent 调用的 ID，第 58 行是对应回执的调用 ID |
| `live01-w000-0001.json` | 子会话第 33 行是智能体 ID，第 50 行是同一个父调用 ID，角色为实验设计复核 |
| `live01-w000-0002.json`、`live01-w000-0003.json` | 另两个子会话分别负责吞吐和延迟复核 |

Claude Code 也可以用一次 `Workflow` 工具调用建立多个子会话。导出器递归读取 `subagents/workflows/<run>/agent-*.jsonl`，把父会话中的 `toolUseResult.runId` 与同一条回执的 `tool_use_id` 配对。子会话的 `provenance.workflow_run_id` 和 `workflow_tool_call_id` 分别指向工作流和父工具调用，`workflow_phase`、`workflow_label` 记录阶段和分工。直接 `Agent` 委派仍使用 `parent_tool_call_id`。工作流的一次启动可以对应多个助手，每名助手又可能拆成多行。计数时按原会话和智能体 ID 去重。

[真实多智能体对照](../../../exp/claude-delegation/README.md)里，`review-cabd4477-auto-plain-2.1.351-3-w000-0003.json` 和 `…-0004.json` 来自同一名助手。是否交回结果看工作流的 `journal.jsonl` 中是否有对应 `agentId` 的 `result` 及父工具的结束事件。只有工具启动或部分回复时，仍可用来排查，没有自动加入训练集。

每个监督目标的原始行号、请求引用和消息 ID 保存在 `provenance.targets`。早期报文缺失时，`exchange` 可为空，此时使用同一请求链的后续完整输入和会话记录。

## 如何生成监督目标

1. `catalog` 按成片索引中每段素材的内容摘要关联原始视频目录，把相同来源、原始记录或原片摘要连成一组。固定种子 20261216，将 2.5% 的源视频组留给评估。
2. `transcript` 沿用 `agent-scaffold-trajectory-export` 的会话发现、回复分块归并和工具转换思路。读取主 JSONL 与同名目录中的子会话，按 `agentId` 或子路径分组。用 `requestRef` 连接请求和客户端实际保留的回复，按 `apiBlockIndex` 归并内容。遇到 `compact_boundary` 结束当前窗口。请求链断开、历史结构或工具集合变化也会切开，最后一个窗口照常保留。
3. `capture` 用 HTTP 的 `request-id` 定位 SQLite 中的请求和响应，按偏移解压 zstd 数据块，解析流式回复。旧版子会话缺少请求引用时，用唯一的响应消息 ID 找回原请求。无法唯一关联的子会话需要核查，发布会停止。
4. `export` 从窗口末端完整输入恢复历史，补入末轮回答。通过消息位置和客户端块确认历史里的监督目标。`compact` 通过会话里实际插入的摘要找到对应 HTTP 请求，单独监督这一次摘要输出。未被采纳、截断和缺少可见动作的回复不生成标签。压缩后的摘要可作为新窗口的条件。
5. `swift` 按调用 ID 配对工具回执，按实际顺序提取图片。所有助手消息都显式写入布尔值 `loss`。参与监督的回复包含思考、正文和工具调用。即使工具返回错误，发起调用和后续纠错的助手回复也照常监督。工具回执、用户消息、系统输入、视觉输入和重复历史只提供上下文。
6. 用训练镜像内的 Qwen4 模板计算实际长度。v2 将超过 262,144 token 的样本整行排除。极端长宽比图片保留原文件，另存短边补白副本。`verify` 逐行检查监督目标唯一性、配对、原图路径、模板长度、打包索引覆盖及原片隔离。

## 构建普通请求中间数据

以下命令会写入选定批次的 `ms-swift-sft`。训练运行时保持该批次不变。导出端使用 Linux、Python 3.10+ 和 [requirements.txt](requirements.txt)。H4 的依赖在 `env/trajectory`。训练端见 [H5 训练说明](../../../exp/qwen4-sft/README.md)。

输入批次需已有 `training-index/completed.jsonl`。每行至少包含 `id`、`lwm_clip_id`、`video`、`session_id`、`capture`、`trace`、`transcript`。最后三项是相对批次根目录的路径。v8b 使用 [lab-video-curated](https://modelscope.cn/datasets/Lab-World-Model/lab-video-curated) 的 `selected` 目录，SQLite 索引来自 `metadata/snapshots/e78dae1feeb35fe01a989991b048a4edc3f33f7c0d443fd4884dc1c3f00145e6/catalog.sqlite.zst`。两台机器可共用已解压的索引。

```bash
umask 077
export PYTHONPATH="$PWD/src:$PWD/env/trajectory"
catalog=$PWD/data/deepseek-v41-flash-1214/v8b/ms-swift-sft/.build/catalog.db
batch=$PWD/data/deepseek-v41-flash-1214/${RUN_ID:?set a new batch ID}
d=$batch/ms-swift-sft
python3 -m codemotion.trajectory.catalog "$batch" "$catalog"
python3 -m codemotion.trajectory.export "$batch" --workers 40
python3 -m codemotion.trajectory.publish "$d"
```

需要同时导出摘要时，从此处切换到 [v2 操作步骤](WHOLE_WINDOWS.md#在新目录重建)，将刚导出的目录指定为 `src`。下文仅供复查 v1 的拆分结果。

## 历史 v1 导出复现

在 H5 上执行下一段。导出有问题时先核对 `.build/receipts/<id>.json`。可以用 `export --only ids.txt --force` 只重建指定任务，再发布。使用同一项目绝对路径，重新登录时重新设置上面的环境变量。

```bash
export Q4_DATA=$d/training Q4_WORKERS=80
q=$PWD/exp/qwen4-sft
tag=$RUN_ID-initial
Q4_TAG=$tag bash "$q/prep.sh" audit train held
```

首次检查可能因超长返回 1。核查 `$q/runs/$tag/{train,held}.summary.json`，仅对长度或极端比例图片进行以下修复。其他模板报错需要先定位。每个新数据集只执行一次 `refine`。

```bash
python3 -m codemotion.trajectory.refine "$d" "$q/runs/$tag"
python3 -m codemotion.trajectory.publish "$d"
Q4_TAG=$RUN_ID bash "$q/prep.sh" audit train held --reuse-tag "$tag"
```

若有新发现的超长行，运行 `python3 -m codemotion.trajectory.resplit "$d" "$q/runs/$RUN_ID"`，换新标签再检查。模型、模板和图像均未更换时，可复用前一次已通过的相同行。以下命令中的 `Q4_TAG` 指向最后一次全量通过的标签。

```bash
Q4_TAG=${Q4_TAG:-$RUN_ID}
Q4_TAG=$Q4_TAG bash "$q/prep.sh" fit --probe-visual
python3 -m codemotion.trajectory.verify "$d" "$q/runs/$Q4_TAG"
```

## v8b 的 v1 实测

2026-12-17 的导出覆盖 2,953 条已完成会话，关联 2,681 个来源组。数据选择采用可恢复轨迹的成功会话，未额外要求成片逐帧对齐或每个 HTTP 报文都完整。11,869 个早期回复从同链后续请求核对恢复。6,387 次压缩边界由会话记录给出。该批没有独立子会话。另用 H4 原生 Claude Code 的[真实并行复核任务](../../../exp/v8f/REVIEW.md)验收，主会话及三个子会话分别对应 2、1、1、1 个监督目标，未混入训练集。

| 分组 | 原视频组 | 片段 | 样本 | 含视觉的输入 token | 监督 token | 监督回复 | 训练包 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 训练 | 2,614 | 2,880 | 9,692 | 2,011,054,211 | 975,903,653 | 621,178 | 8,435 |
| 留出 | 67 | 73 | 230 | 45,562,037 | 22,387,811 | 14,494 | 190 |

共引用 287,136 张不同图片。515 行需要长度拆分，5 张极窄图使用补白副本。训练集最长 262,143 token。实际模板标注了 775,939 次训练工具调用和 18,007 次验证工具调用。发布前用 `verify` 逐条对照可读 JSON、训练行、模板审核记录和拼包计划，通过后才输出行号索引。`fit` 还会核对 Swift 落盘的 Arrow 缓存，覆盖助手回复拆出的每个工具调用及其监督标记。详见 `.build/verified.json` 和 `exp/qwen4-sft/runs/v8b-tools/*.summary.json`。
