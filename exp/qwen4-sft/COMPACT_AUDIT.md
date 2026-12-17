# H4 的 v8b compact 数据预审

在 H4 项目的 `exp/qwen4-sft` 下调用 [compact_audit.sh](compact_audit.sh)。默认动作 `check` 只读旧版 Arrow 缓存，附带内存中的合成摘要测试。脚本仅做 CPU 审计和打包，无训练、服务切换或权重写入逻辑。

| 参数 | 默认值 |
| --- | --- |
| `Q4_DATA` | 项目 `data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2/training`，也识别直接在 v2 根目录的 train 和 held |
| `Q4_ASSETS` | 同批旧版 `ms-swift-sft/training/assets/image`，同路径只读挂载 |
| `Q4_REUSE_TAG` | `v8b-tools`，按 train 与 held 分开复用已通过行 |
| `Q4_TAG` | `v8b-v2`，新报告及缓存位于 `runs/$Q4_TAG/` |
| `Q4_WORKERS` | 8，CPU 份额权重 64，进程 nice 17 |
| `Q4_HOST_MEMORY` | `72g`，容器额外交换空间为零，可据 CPU 资源调整 |
| `Q4_CPUSET` | 可选，由主机操作者指定可用核 |

旧版及新版本 Arrow 缓存目录彼此独立。输入文件和原图片均只读。处理器沿用 H5 的 `lwm-swift:qwen4-validated-deps-261208` 镜像与同一私有模板。容器关闭网络，NVIDIA runtime 仅提供依赖的驱动库，启动时确认没有 GPU 设备节点。输出文件仅留在 H4 项目目录内。

## 阶段

```bash
Q4_TAG=v8b-v2-preflight bash compact_audit.sh check
Q4_TAG=v8b-v2 bash compact_audit.sh audit
Q4_TAG=v8b-v2 bash compact_audit.sh fit
```

`all` 顺序执行 `audit` 和 `fit`。若已有超长或异常行，先按审计的零基 `row` 定位原行，用 `offsets` 的真实消息边界在上游拆分。保留原版审计，在新的标签中用 `Q4_REUSE_TAG=v8b-v2` 复用此前通过的行。每次完整审计记录 `train.audit.jsonl`、`held.audit.jsonl`、相应的 `.summary.json` 和带时间戳的日志及退出码。按行号关联，进程写入顺序可能不同。

- 在模型、模板、控制标记与图片未改变的条件下，只有同一 split 中原始 JSONL 行字节完全相同并且状态为 ok 的记录可以复用。新行、修改过掩码的行以及未通过行都要重新编码。复用数量见摘要中的 `reused`。不要原地替换同名图片。
- compact 的重叠处理由上游根据源视频和轨迹完成。保留历史上下文时，已监督的助手消息应显式设 `loss=false`。新增摘要需 `loss=true`。脚本按实际 Swift 模板逐 token 检查掩码。屏蔽历史能避免重复监督，重复上下文仍会消耗输入 token。跨行语义去重需要单独的轨迹核对。
- 编码长度包含图片、工具和系统提示。测量时解除长度截断，超过 262144 时保留完整长度并标记 `overlength`。两组全量同版审计都通过后才能生成 `fit.json`。使用原生拼包、GBS 5、TP8 对应的单数据并行分组，并检查最重图像包、最长单条及拼接标签。训练时仍需另外选择正确的版本、输入和共享图片挂载。

## 已验证

2026-12-17 在 H4 使用 8 个 CPU worker 预检旧版 train 16 行及 held 4 行，计 4,511,941 个输入 token、717 张图。原模板的逐行长度、标签、工具、图片及消息边界与已有审计一致。训练样本测得约 47.4 万 token/s，实际耗时受主机负载和变更行长度影响。另用合成样本检查旧回复和工具调用被屏蔽、无思考的新摘要拥有 11 个监督 token。263372 token 的样本完整测量后标记超长。预检日志在 H4 `runs/v8b-v2-preflight/compact-check-*.log`。上述结果只覆盖前置检查。
