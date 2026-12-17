# H4 的 v8b compact 数据预审

在 H4 项目的 `exp/qwen4-sft` 下调用 [compact_audit.sh](compact_audit.sh)。默认动作 `check` 只读旧版 Arrow 缓存，附带内存中的合成摘要测试。脚本仅做 CPU 审计和打包，无训练、服务切换或权重写入逻辑。

| 参数 | 默认值 |
| --- | --- |
| `Q4_DATA` | 项目 `data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2/training`，也识别直接在 v2 根目录的 train 和 held |
| `Q4_ASSETS` | 新版 `ms-swift-sft-v2/training/assets/image`，同路径只读挂载。旧版图片目录也以只读形式挂载，供硬链接核对 |
| `Q4_REUSE_TAG` | `v8b-tools`，按 train 与 held 分开复用已通过行 |
| `Q4_EXTRA_REUSE_TAGS` | 对 `Q4_TAG=v8b-v2` 的 audit 和 all，默认额外匹配 `v8b-compact-source`。其他标签可显式指定逗号分隔的来源，显式空串关闭额外来源 |
| `Q4_TAG` | `v8b-v2`，新报告及缓存位于 `runs/$Q4_TAG/` |
| `Q4_WORKERS` | 16，CPU 份额权重 64，进程 nice 17 |
| `Q4_HOST_MEMORY` | `96g`，容器额外交换空间为零，可据 CPU 资源调整 |
| `Q4_CPUSET` | 可选，由主机操作者指定可用核 |

旧版及新版本 Arrow 缓存目录彼此独立。输入文件和原图片均只读。处理器沿用 H5 的 `lwm-swift:qwen4-validated-deps-261208` 镜像与同一私有模板。容器关闭网络，NVIDIA runtime 仅提供依赖的驱动库，启动时确认没有 GPU 设备节点。输出文件仅留在 H4 项目目录内。

## 阶段

```bash
Q4_TAG=v8b-v2-preflight bash compact_audit.sh check
Q4_TAG=v8b-v2 bash compact_audit.sh audit
Q4_TAG=v8b-v2 bash compact_audit.sh fit
```

`all` 顺序执行 `audit` 和 `fit`。新版的普通轨迹与压缩请求共用整行筛选规则。只有模板完整展开后长度不超过 262144 且标签检查通过的整行可以进入训练清单。超长整行排除，不做拆分或截断。其余异常需单独排查。

压缩请求的筛选源位于 `runs/v8b-compact-source/`。把 `{split}.audit.jsonl` 中的零基 `row` 与 `inputs/{split}.index` 及 `inputs/{split}.jsonl` 对齐。多进程按完成顺序写入，不能用审计报告的物理行号。保留原始状态、长度和来源，发布时在新清单中选取合格行。单独的源审计发现超长时返回 1，须确认两份 summary 都已写完且不存在未解释的其他状态。

最终清单可用相同的 `Q4_TAG` 重跑。上一轮数值报告在 `.audit-history/<时间戳>/`，继续沿用未改行。中断时只复用完整写入且标记 ok 的记录。每次完整审计记录 `train.audit.jsonl`、`held.audit.jsonl`、相应的 `.summary.json` 和带时间戳的日志及退出码。

- 在模型、模板、控制标记与图片未改变的条件下，复用同一 split 中字节完全相同且状态为 ok 的记录。若只有顶层 `images` 中的目录前缀从旧版变为新版，将路径前缀回译后匹配原始行摘要，逐张确认设备号和 inode 相同。路径替换涉及正文、图片指向其他 inode、掩码发生变化或上次未通过时均重新编码。日志中的 `linked_rows` 和 `prior_same_tag` 分别表示通过硬链接和同标签历史复用的数量，总量见 `reused`。同名图片需保持不可变。
- 硬链接回译只适用于主来源 `v8b-tools`。额外来源和同标签历史均须通过逐行原字节摘要核对，日志 `extra_exact` 按来源列出命中数。只读挂载历史数值报告和摘要，不挂载额外来源的素材。
- 为避免重复测量，首轮筛选允许从 `v8b-compact-source` 带入同版模板、同一 split、行字节完全相同且长度大于 262144 的 `overlength` 结果，日志中的 `reused_overlength` 单独列出其数量。原状态保留在报告内，完整审计会返回 1，`fit` 也会拒绝这份清单。只有过滤后重新审计全部 ok 的清单才能打包。
- compact 的重叠处理由上游根据源视频和轨迹完成。保留历史上下文时，已监督的助手消息应显式设 `loss=false`。新增摘要需 `loss=true`。脚本按实际 Swift 模板逐 token 检查掩码。屏蔽历史能避免重复监督，重复上下文仍会消耗输入 token。跨行语义去重需要单独的轨迹核对。
- 编码长度包含图片、工具和系统提示。测量时解除长度截断，超过 262144 时保留完整长度并标记 `overlength`。两组全量同版审计都通过后才能生成 `fit.json`。使用原生拼包、GBS 5、TP8 对应的单数据并行分组，并检查最重图像包、最长单条及拼接标签。训练时仍需另外选择正确的版本、输入和共享图片挂载。

## 已验证

2026-12-17 在 H4 使用 8 个 CPU worker 预检旧版 train 16 行及 held 4 行，训练样本约 47.4 万 token/s。16 个 worker 时 train 48 行共 10,159,936 token、1645 张图，约 91.7 万 token/s。两次均与原模板既有长度、标签、工具、图片及消息边界一致。若新增 6200 个平均 10–20 万 token 的窗口，按 16 个 worker 估算纯编码约 11–23 分钟，另计全量 JSONL 读取、缓存及拼包耗时。

合成测试覆盖硬链接、同内容独立文件、掩码变化、旧编码配置和中断后的部分报告。旧回复和工具调用被屏蔽，无思考的新摘要拥有 11 个监督 token。263372 token 的样本完整测量后标记超长。预检日志在 H4 `runs/v8b-v2-preflight*/compact-check-*.log`。

2026-12-17 07:42–07:59 UTC 在 H4 用 16 个 CPU worker 完成 6386 条独立 compact 请求的全量模板审计。来源为 `.build/compact/rows`，按文件名排序，保留来源 split，用正式 `training_row` 导出。1 个极窄图引用改为已存在的同目录补白版本，源目录未修改。

| 分组 | 全部 | 合格 | 超过 262144 | 其他异常 |
| --- | ---: | ---: | ---: | ---: |
| train | 6240 | 4585 | 1655 | 0 |
| held | 146 | 108 | 38 | 0 |
| 合计 | 6386 | 4693 | 1693 | 0 |

全部行共 6386 个摘要监督目标，468007 个历史助手位置被屏蔽。超长行保有未截断的完整长度和原来源。本轮仅执行审计，未启动训练。

## v2 首轮合并清单

H4 于 2026-12-17 07:59:57 UTC 使用 24 个 CPU worker 启动一次 `Q4_TAG=v8b-v2` 审计，日志为 `runs/v8b-v2/first-audit.log`。训练清单复用 14860 行，留出清单复用 356 行，另编码 542 行。复用的全部 6386 条 compact 行都与原审计的状态和完整长度一致。两个分组的零基 row 均连续且无重复。退出码 1 全部来自超长条件。

| 分组 | 首轮行数 | 合格普通行 | 合格 compact 行 | 超长普通行 | 超长 compact 行 | 合格行输入 token | 合格行监督 token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| train | 15392 | 8646 | 4585 | 506 | 1655 | 2827959953 | 959091509 |
| held | 366 | 211 | 108 | 9 | 38 | 66051921 | 22404398 |

第二轮逐行核对 13,231 条训练行和 319 条留出行，所有行均通过。训练包 11,985 个，每步 5 包，完整一轮 2,397 步。H5 只加载训练包，留出包供独立核对。记录见 `runs/v8b-v2/fit.json`、`runs/v8b-v2/whole-identity.json` 和数据集下的 `.build/verified.json`。
