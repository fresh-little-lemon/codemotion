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

`all` 顺序执行 `audit` 和 `fit`。若已有超长或异常行，先按审计的零基 `row` 定位原行，用 `offsets` 的真实消息边界在上游拆分。用相同的 `Q4_TAG` 重跑即可。上轮数值报告在 `.audit-history/<时间戳>/`，继续沿用未改行，超长和失败行重新编码。中断时只复用完整写入且标记 ok 的记录。每次完整审计记录 `train.audit.jsonl`、`held.audit.jsonl`、相应的 `.summary.json` 和带时间戳的日志及退出码。按行号关联，进程写入顺序可能不同。

- 在模型、模板、控制标记与图片未改变的条件下，复用同一 split 中字节完全相同且状态为 ok 的记录。若只有顶层 `images` 中的目录前缀从旧版变为新版，将路径前缀回译后匹配原始行摘要，逐张确认设备号和 inode 相同。路径替换涉及正文、图片指向其他 inode、掩码发生变化或上次未通过时均重新编码。日志中的 `linked_rows` 和 `prior_same_tag` 分别表示通过硬链接和同标签历史复用的数量，总量见 `reused`。同名图片需保持不可变。
- 硬链接回译只适用于主来源 `v8b-tools`。额外来源和同标签历史均须通过逐行原字节摘要核对，日志 `extra_exact` 按来源列出命中数。只读挂载历史数值报告和摘要，不挂载额外来源的素材。即使 compact 预审因某些超长行退出码为 1，仍可复用其余通过的行。
- compact 的重叠处理由上游根据源视频和轨迹完成。保留历史上下文时，已监督的助手消息应显式设 `loss=false`。新增摘要需 `loss=true`。脚本按实际 Swift 模板逐 token 检查掩码。屏蔽历史能避免重复监督，重复上下文仍会消耗输入 token。跨行语义去重需要单独的轨迹核对。
- 编码长度包含图片、工具和系统提示。测量时解除长度截断，超过 262144 时保留完整长度并标记 `overlength`。两组全量同版审计都通过后才能生成 `fit.json`。使用原生拼包、GBS 5、TP8 对应的单数据并行分组，并检查最重图像包、最长单条及拼接标签。训练时仍需另外选择正确的版本、输入和共享图片挂载。

## 已验证

2026-12-17 在 H4 使用 8 个 CPU worker 预检旧版 train 16 行及 held 4 行，训练样本约 47.4 万 token/s。16 个 worker 时 train 48 行共 10,159,936 token、1645 张图，约 91.7 万 token/s。两次均与原模板既有长度、标签、工具、图片及消息边界一致。若新增 6200 个平均 10–20 万 token 的窗口，按 16 个 worker 估算纯编码约 11–23 分钟，另计全量 JSONL 读取、缓存及拼包耗时。

合成测试覆盖硬链接、同内容独立文件、掩码变化、旧编码配置和中断后的部分报告。旧回复和工具调用被屏蔽，无思考的新摘要拥有 11 个监督 token。263372 token 的样本完整测量后标记超长。预检日志在 H4 `runs/v8b-v2-preflight*/compact-check-*.log`。上述结果只覆盖前置检查。
