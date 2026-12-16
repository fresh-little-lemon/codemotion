# 从 Claude Code 会话导出多模态 SFT 轨迹

`codemotion.trajectory` 读取 CodeMotion 保存的 Claude Code 会话、HTTP 索引和压缩报文。一个监督目标对应一条可识别的客户端回复。主会话、子会话、压缩边界和模板长度共同决定样本边界。

## 查看一条训练数据

工作目录为 H4 和 H5 共享的 CodeMotion 项目根目录。下例查看训练集第 1 行对应的展开 JSON。

```bash
batch=$PWD/data/deepseek-v41-flash-1214/v8b
d=$batch/ms-swift-sft
id=$(python3 -c 'import json,sys; print(json.loads(open(sys.argv[1]).readline())["id"])' "$d/training/train.index")
less "$d/raw/$id.json"
```

| 路径 | 内容 |
| --- | --- |
| `training/train.jsonl`、`training/held.jsonl` | Swift 读取的消息、工具定义和图片路径。每行一个样本 |
| `training/train.index`、`training/held.index` | 与相应 JSONL 逐行对应。包含样本 ID、视频、源分组、智能体、压缩窗口序号 |
| `training/assets/image/xx/` | 图片按内容去重，以摘要前两位分目录。训练容器按宿主机绝对路径只读挂载 |
| `raw/<id>.json` | 缩进展开的消息、图片、工具数组和 `provenance`。这里保留每个目标的原始行号、请求引用和消息 ID |
| `.build/verified.json` | 发布后逐行核对、分组、图像和实际训练标签统计 |

`provenance.compact_index` 从 0 开始。多段拆分时 `parent` 指向拆分前的样本 ID。若早期报文缺失，`exchange` 可为空，此时以同一请求链后续完整输入和会话记录为依据。原始报文仍保存在 v8b 的抓包目录。

子会话另有三个可选字段。`agent_type` 记录分工，`spawn_depth` 记录层数，`parent_tool_call_id` 对应父会话的 `tool_calls[].id`。这些值取自同名 `.meta.json`，不按时间顺序猜测。客户端没有提供时只保留可确认的会话标识。

## 如何生成监督目标

1. `catalog` 按成片索引中每段素材的内容摘要关联原始视频目录，把相同来源、原始记录或原片摘要连成一组。固定种子 20261216，将 2.5% 的源视频组留给评估。
2. `transcript` 沿用 `agent-scaffold-trajectory-export` 的会话发现、回复分块归并和工具转换思路。读取主 JSONL 与同名目录中的子会话，按 `agentId` 或子路径分组。用 `requestRef` 连接请求和客户端实际保留的回复，按 `apiBlockIndex` 归并内容。遇到 `compact_boundary` 结束当前窗口。请求链断开、历史结构或工具集合变化也会切开，最后一个窗口照常保留。
3. `capture` 用 HTTP 的 `request-id` 定位 SQLite 中的请求和响应，按偏移解压 zstd 数据块，解析流式回复。旧版子会话缺少请求引用时，用唯一的响应消息 ID 找回原请求。无法唯一关联的子会话需要核查，发布会停止。
4. `export` 从窗口末端完整输入恢复历史，补入末轮回答。通过消息位置和客户端块确认历史里的监督目标。服务端摘要、未被客户端采纳的请求、截断和缺少可见动作的回复均不生成独立标签。压缩后的摘要可作为新窗口的条件。
5. `swift` 先按调用 ID 配对工具回执，再按实际顺序提取图片。思考用 `<think>` 标签，工具参数和训练行的工具定义序列化为 JSON 字符串。只有标记 `loss=true` 的助手回复参与监督。默认屏蔽产生明确工具错误的那一轮，保留其后的纠错行为。
6. 用训练镜像内的 Qwen4 模板计算实际长度。超长时 `refine` 保留系统和开场指令，按完整动作边界分段。重叠历史关闭监督。极端长宽比图片保留原文件，另存短边补白副本。`verify` 逐行检查监督目标唯一性、配对、原图路径、模板长度、打包索引覆盖及原片隔离。

## 在新数据目录重新构建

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

在 H5 上执行下一段。导出有问题时先核对 `.build/receipts/<id>.json`。可以用 `export --only ids.txt --force` 只重建指定任务，再发布。使用同一项目绝对路径，重新登录时重新设置上面的环境变量。

```bash
export Q4_DATA=$d/training Q4_WORKERS=80
q=$PWD/exp/qwen4-sft
tag=$RUN_ID-initial
Q4_TAG=$tag bash "$q/prep.sh" audit train held
```

首次检查可能因超长返回 1。核查 `$q/runs/$tag/{train,held}.summary.json`，仅对长度或极端比例图片进行以下修复。其他模板报错需要先定位。每个新数据集只执行一次 `refine`，用于处理错误动作和初次拆分。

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

## v8b 实测

2026-12-17 的导出覆盖 2,953 条已完成会话，关联 2,681 个来源组。数据选择采用可恢复轨迹的成功会话，未额外要求成片逐帧对齐或每个 HTTP 报文都完整。11,869 个早期回复从同链后续请求核对恢复。6,387 次压缩边界由会话记录给出。该批没有独立子会话。另用 H4 原生 Claude Code 的[真实并行复核任务](../../../exp/v8f/REVIEW.md)验收，主会话及三个子会话分别对应 2、1、1、1 个监督目标，未混入训练集。

| 分组 | 原视频组 | 片段 | 样本 | 含视觉的输入 token | 监督 token | 监督回复 | 训练包 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 训练 | 2,614 | 2,880 | 9,692 | 2,011,054,211 | 933,601,580 | 602,456 | 8,435 |
| 留出 | 67 | 73 | 230 | 45,562,037 | 21,405,533 | 14,058 | 190 |

共引用 287,136 张不同图片。515 行需要长度拆分，5 张极窄图使用补白副本。19,158 条产生工具错误的回复仅用作历史。训练集最长 262,143 token。原始统计可从 `.build/verified.json`、`.build/refine.json`、`exp/qwen4-sft/runs/v8b-final/*.summary.json` 复核。
