# v8b 整条轨迹和自动压缩

H4、H5 共用项目目录 `/data/data1/lwm_workspace/gsy/codemotion`。本轮训练数据在 `data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2/`。从 `train.tsv` 或 `held.tsv` 的第二列打开 `raw/<id>.json`。同一行在 `training/<split>.jsonl` 里使用字符串形式的工具定义并省去来源字段。训练和人工检查用的是同一份消息、图片顺序和监督开关。

## 先看一对实际样例

打开 `raw/v8b_b7e1329886c0cabd4477-w000-0000.json` 和 `raw/v8b_b7e1329886c0cabd4477-w000-compact0000.json`。第一份是复刻工作轨迹，第二份是 Claude Code 请模型总结工作的请求。它们前 232 条消息的内容相同。

- 工作轨迹最后一条回复读了 `review/stills/r_3.00.jpg` 和 `r_13.00.jpg`。完整轨迹有 89 个监督目标。
- 压缩请求在共同历史后追加总结指令。唯一监督目标是最后的摘要回复，历史全部为输入。
- 两张图在发起压缩前就已返回。客户端把这轮调用和原图保留在压缩后的第一条请求中。普通轨迹的旧工具调用作输入，下一次新决定才算 loss。

`review/compact/v8b_b7e1329886c0cabd4477-w000/` 里的 `timeline.json` 记录工具调用、工具结果、压缩和下一次请求的时间。`before-compact.json`、`compact.json`、`after-compact.json` 是筛选前的对照，可能有超长记录。训练成员以两个 TSV 为准。

另一个例子是 `raw/v8b_32c69be14f97af6fa473-w001-0002.json`。旧导出在检查白模目录时提前写了一份短记录。短记录的 194 条消息和 23 张图片都包含在长记录中，工具定义也相同。合并后仅保留长记录，将 90 个旧目标和 3 个新目标合为 93 个。原请求引用、回复 ID 和位置仍保存在 `provenance.targets`。

## 处理顺序

1. `compact.py` 从 transcript 中定位压缩边界和接续摘要。按摘要正文匹配 HTTP 记录，取实际请求和实际回复。重试只保留客户端采用的版本。截断的摘要不参与监督。
2. `whole.py` 将旧版长度拆分回溯到完整窗口，按请求 ID 恢复所有有效目标，包括报错工具和并行调用。随后 `dedupe.py` 在同一任务、智能体和压缩窗口内对照消息、图片、工具定义，整段完全包含时只留长记录并合并标签。压缩分支随后单独加入。
3. 模板实测包含图片、工具、输入和输出。长度不超过 262,144 才保留。普通和压缩分支分别判断，超限整条排除。不会拆成 p00、p01。未采用和超限条目不出现在 `raw` 或最终 JSONL。
4. `publish.py` 复用原视频分组和确定性顺序。逐行对照原始 JSON、JSONL、Swift Arrow 以及展开后的标签。检查包内位置从零开始，跨样本首 token 无监督，每行只进入一个训练包。留出集独立存放，训练禁用评测。

## 批次统计

| 分组 | 工作轨迹 | 压缩请求 | 输入 token | 监督 token |
| --- | ---: | ---: | ---: | ---: |
| train | 8,646 | 4,585 | 2,827,959,953 | 959,091,509 |
| held | 211 | 108 | 66,051,921 | 22,404,398 |

覆盖 2,952 个会话、2,680 个原片来源。一个会话的全部样本都超长。原始 6,387 次压缩中，6,356 次把最后的调用及结果带到下一轮，24 次将调用及结果送入压缩请求，7 次的最后一轮没有工具。6,386 份完整的摘要中有 1,693 份超长。普通轨迹合并 35 份短记录，再排除 515 份超长记录。

重新核查 13,550 行，共 600,326 个不同的监督回复和 741,750 个不同的受监督工具调用。普通行中没有在相同输入下被完整包含的短记录。仍有 13 对上下文的可用工具发生变化，另有 23 对的过往图片不同。保留这两类输入差异，历史的动作只监督一次。压缩分支的长历史需要单独前向计算，仅训练集的摘要分支就有 1,078,165,412 个输入 token，51,515,572 个监督 token。

## 在新目录重建

在 H4 项目根目录执行。指定未使用的新目录和新标签，旧数据保留只读。需要同一文件系统的图片硬链接，及已完成的普通会话导出和抓包。准备环境和训练镜像见 [训练指南](../../../exp/qwen4-sft/README.md)。

```bash
umask 077
export PYTHONPATH="$PWD/src:$PWD/env/trajectory"
base=$PWD/data/deepseek-v41-flash-1214/v8b
src=$base/ms-swift-sft
dest=$base/ms-swift-sft-${NEW_DATA_ID:?choose a fresh directory}
q=$PWD/exp/qwen4-sft
export Q4_TAG=${NEW_RUN_ID:?choose a fresh tag}
export Q4_DATA="$dest/training" Q4_ASSETS="$dest/training/assets/image"
mkdir "$dest" && mkdir -p "$Q4_ASSETS" || exit 1
cp -al "$src/training/assets/image/." "$Q4_ASSETS/"
python3 -Bm codemotion.trajectory.compact "$src" "$dest"
python3 -Bm codemotion.trajectory.whole "$dest" --from-export "$src"
python3 -Bm codemotion.trajectory.timing "$dest"
python3 -Bm codemotion.trajectory.publish "$dest"
bash "$q/compact_audit.sh" audit
```

首轮可能因超长返回 1。核对 `runs/$Q4_TAG/{train,held}.summary.json`，确认只有 ok 和 overlength。出现解码错误、缺图、模板不一致等异常时先修复。过滤程序仅移除新目录内实测超长的 JSON，保留原始会话和排除清单。

```bash
python3 -Bm codemotion.trajectory.whole "$dest" --filter-audit "$q/runs/$Q4_TAG"
python3 -Bm codemotion.trajectory.publish "$dest"
bash "$q/compact_audit.sh" all
python3 -Bm codemotion.trajectory.verify "$dest" "$q/runs/$Q4_TAG"
python3 -Bm codemotion.trajectory.identity "$dest" "$q/runs/$Q4_TAG"
```

检查 `.build/verified.json`、`.build/excluded.jsonl`、`review/compact/timing.stats.json`，以及 `runs/$Q4_TAG/fit.json`。原始 trace、transcript、图片、完整请求及密钥仅在服务器上保存。
